from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


@dataclass(frozen=True)
class Mutation:
    name: str
    path: str
    original: str
    mutant: str

    def apply(self, root):
        target = root / self.path
        source = target.read_text()
        if source.count(self.original) != 1:
            raise SystemExit(f"反例与源码不再对应，请检查「{self.name}」和 {self.path}")
        target.write_text(source.replace(self.original, self.mutant))


@dataclass(frozen=True)
class Probe(Mutation):
    function: str
    goal: str


@dataclass(frozen=True)
class InvalidCall(Mutation):
    diagnostic: str


INVALID_CALLS = (
    InvalidCall("把时长用作截止时刻", "scheduling.rt",
                "nanio::time::sleep_until(at)", "nanio::time::sleep_until(Duration::ZERO)",
                "expected `Instant`, found `Duration`"),
    InvalidCall("重复使用通道发送许可", "contracts.rt",
                "slot.send(42)?;", "slot.send(42)?; slot.send(17)?;",
                "this value may have been moved"),
    InvalidCall("任务分离后继续等待", "ownership.rt",
                "drop(parent);", "parent.detach(); let _ = parent.await;",
                "this value may have been moved"),
)


LINEAR = (
    Mutation("关闭时遗忘未完成任务", "runtime.rt",
             "prev.cancel();", "let lost_task = prev;"),
    Mutation("忽略必要的工作线程通知", "runtime.rt",
             "worker.notify(notice);\n        if self.lanes.len()",
             "let lost_notice = notice;\n        if self.lanes.len()"),
    Mutation("广播通知被丢弃", "sync/notify.rt",
             "queue.send();", "let lost_broadcast = queue;"),
    Mutation("丢弃取消交接动作", "driver.rt",
             "match reactor.registry.cancel(id) {",
             "let lost_cancel = reactor.registry.cancel(id);\n        match Withdrawal::Ignore {"),
    Mutation("丢弃完成处理动作", "driver/registry.rt",
             "match self.requests.complete(id, value) {",
             "let lost_arrival = self.requests.complete(id, value);\n        match Arrival::Stale {"),
    Mutation("立即发送后忘记通知接收端", "sync/mpsc.rt",
             "reader.send();\n        Ok(())\n    }\n\n    pub fn reserve",
             "let lost_reader = reader;\n        Ok(())\n    }\n\n    pub fn reserve"),
    Mutation("预留发送后忘记通知接收端", "sync/mpsc.rt",
             "reader.send();\n        Ok(())\n    }\n}\n\nimpl<T: Drop> Receiver",
             "let lost_permit = reader;\n        Ok(())\n    }\n}\n\nimpl<T: Drop> Receiver"),
    Mutation("异步发送后忘记通知接收端", "sync/mpsc.rt",
             "reader.send();\n        Poll::Ready(Ok(()))", "let lost_async = reader;\n        Poll::Ready(Ok(()))"),
    Mutation("释放许可后丢弃唤醒责任", "sync/semaphore.rt",
             "self.count = 0;\n        wakes.send();",
             "let lost_wakes = wakes;\n        self.count = 0;"),
    Mutation("忽略任务控制字的路由", "runtime/control.rt",
             "match self.signal(cancel) {",
             "let lost_route = self.signal(cancel);\n        match Action::Finished {"),
)


LIBRARY = (
    Probe("预留一个发送名额却登记两个", "sync/waiters.rt",
          "let node = Node::Assigned(Grant::One(1));", "let node = Node::Assigned(Grant::One(2));",
          "sync-waiters-impl-Waiters-hold", "returns-clause-received"),
    Probe("新建句柄即分离任务", "runtime/completion.rt",
          "completion: Some(completion), submitted, consumer", "completion: None, submitted, consumer",
          "runtime-completion-impl-JoinHandle-T-P-new", "returns-clause-attached"),
    Probe("颠倒固定选择优先级", "task.rt",
          "Select { right_first: false,", "Select { right_first: true,",
          "task-select_biased", "returns-clause-priority"),
    Probe("丢弃提前完成的输出", "task.rt",
          "self.output = Some(value);", "self.output = None;",
          "task-impl-Stored-F-put", "returns-clause-saved"),
    Probe("写锁误领一份许可", "sync/rwlock.rt",
          "self.claim(self.gate.try_acquire_many(READERS)?)", "self.claim(self.gate.try_acquire()?)",
          "sync-rwlock-impl-RwLock-T-try_write", "claim-requires-clause-access"),
    Probe("遗漏取消退款", "sync/semaphore.rt",
          "            self.available += count;\n        }\n        self.distribute()",
          "            self.available += 0;\n        }\n        self.distribute()",
          "sync-semaphore-impl-State-cancel", "invariant_of-self"),
    Probe("互斥锁取消时遗失队首预留", "sync/mutex.rt",
          "Wake(if self.waiters.unregister(ticket).is_some() { self.waiters.one() } else { None })",
          "self.waiters.unregister(ticket); Wake(None)",
          "sync-mutex-impl-State-T-cancel", "returns-clause-successor"),
    Probe("取消发送后未转交腾出的名额", "sync/mpsc.rt",
          "self.reserved -= 1;\n        Self::handoff(&mut self.writers, &mut self.reserved)",
          "self.reserved -= 1;\n        Wake(None)",
          "sync-mpsc-impl-State-T-cancel", "returns-clause-successor"),
    Probe("预留容量被抢占", "sync/mpsc.rt",
          "self.values.len() < self.capacity - self.reserved", "self.values.len() < self.capacity",
          "sync-mpsc-impl-State-T-available", "returns"),
    Probe("通道逆序接收", "sync/mpsc.rt",
          "let value = self.values.pop_front()?;", "let value = self.values.pop_back()?;",
          "sync-mpsc-impl-State-T-pop", "returns-clause-first"),
    Probe("队首预算少算一个", "sync/waiters.rt",
          "if *count > available", "if *count >= available",
          "sync-waiters-impl-Waiters-assign", "returns-then-count-available-clause-granted"),
    Probe("跳过排队线程直接领取", "sync/mutex.rt",
          "if self.waiters.occupied()", "if false",
          "sync-mutex-impl-State-T-take", "returns-clause-issued"),
    Probe("写锁获取失败时丢弃共享值", "sync/rwlock.rt",
          "slot.put(Value::Shared(shared), share);", "drop((shared, share));",
          "sync-rwlock-impl-Value-T-claim", "returns-in-Err-clause-kept"),
    Probe("归还时遗失锁内值", "sync/ledger.rt",
          "self.value = Some(value);", "self.value = None;",
          "sync-ledger-impl-Exclusive-T-put", "returns-clause-saved"),
    Probe("单次通知取消后不转交", "sync/notify.rt",
          "{ self.give() } else { Wake(None) }", "{ Wake(None) } else { Wake(None) }",
          "sync-notify-impl-State-cancel", "returns-clause-refund"),
    Probe("主动让出抢在待恢复任务前面", "runtime/queue.rt",
          "AfterPoll::Yielded(run) => self.ready.push_back(run),",
          "AfterPoll::Yielded(run) => self.ready.push_front(run),",
          "runtime-queue-impl-Queue-next", "returns-clause-handoff"),
    Probe("分配许可后丢弃队首唤醒", "sync/semaphore.rt",
          "return Wakes::One(first);", "return Wakes::Idle;",
          "sync-semaphore-impl-State-distribute", "returns-then-not-has_waiting-clause-first"),
    Probe("广播颠倒等待顺序", "sync/waiters.rt",
          "Broadcast(wakes)\n    }", "wakes.reverse(); Broadcast(wakes)\n    }",
          "sync-waiters-impl-Waiters-broadcast", "returns-clause-sent"),
    Probe("信号量颠倒后续通知", "sync/semaphore.rt",
          "Wakes::Many(first, rest)\n    }", "rest.reverse(); Wakes::Many(first, rest)\n    }",
          "sync-semaphore-impl-State-distribute", "returns-clause-sent"),
    Probe("丢失取消位", "runtime/control.rt",
          "QUEUED | CANCEL", "QUEUED",
          "runtime-control-request", "returns-clause-flags"),
    Probe("恢复到相邻槽", "runtime/control.rt",
          "Action::Restore(index, slot)\n}", "Action::Restore(index, slot.wrapping_add(1))\n}",
          "runtime-control-route", "returns-clause-located"),
    Probe("选择自身作为窃取目标", "runtime.rt",
          "let next = index + step;", "let next = index;",
          "runtime-peer", "returns-clause-valid"),
    Probe("错误编号取回任务", "runtime/parking.rt",
          "if run.control.id == id", "if run.control.id != id",
          "runtime-parking-impl-Parking-take", "returns-clause-matched"),
    Probe("窃取颠倒顺序", "runtime/queue.rt",
          "self.ready.push_front(run);", "self.ready.push_back(run);",
          "runtime-queue-impl-Queue-take_half", "loop-left-preserved"),
    Probe("等待任务结果时未登记通知", "runtime/completion.rt",
          "slot.output.subscribe(waiter);", "drop(waiter);",
          "runtime-completion-impl-Completion-T-P-poll-closure-1-FnOnce-call_once", "returns"),
    Probe("登记等待方时保留旧唤醒目标", "output.rt",
          "*previous = waiter;", "drop(waiter);",
          "output-impl-Output-T-W-2-subscribe", "returns-clause-subscribed"),
    Probe("丢弃已发布结果", "output.rt",
          "Output::Published(value) => Some(value)", "Output::Published(value) => None",
          "output-impl-Output-T-W-2-take", "returns-clause-received"),
    Probe("已完成任务重新入队", "runtime.rt",
          "let pending = if done { drop(job);", "let pending = if !done { drop(job);",
          "runtime-impl-Runnable-advance", "invariant_of-run"),
    Probe("领取时不更新读权", "runtime/completion.rt",
          "consumer.advance(&mut slot.read);", "",
          "runtime-completion-impl-Completion-T-P-receive", "returns-clause-taken"),
    Probe("重复轮询时遗忘原登记", "driver/operation.rt",
          "return ticket.driver.check(ticket.id, signal, &mut self.transfer);",
          "self.registration = Registration::Fresh; return Ok(None);",
          "driver-operation-impl-Io-a-check", "returns-in-Waiting-clause-retained"),
    Probe("新请求重复使用首槽编号", "driver/registry/requests.rt",
          "let id = first_id(key);", "let id = first_id(0);",
          "driver-registry-requests-impl-Requests-reserve", "returns-clause-fresh"),
    Probe("忽略迟到完成的代数", "driver/registry/requests.rt",
          "if slot.id != id || !matches!(slot.status, Status::Waiting(_, _) | Status::Abandoned(_))",
          "if !matches!(slot.status, Status::Waiting(_, _) | Status::Abandoned(_))",
          "driver-registry-requests-impl-Requests-complete", "returns-clause-route"),
    Probe("放弃请求时提前释放引用", "driver/registry/requests.rt",
          "slot.status = Status::Abandoned(keep);", "slot.status = Status::Abandoned(None);",
          "driver-registry-requests-impl-Requests-abandon", "returns-clause-held"),
    Probe("缓冲包未计入缓存预算", "driver/registry/requests.rt",
          "*cached = used + self.charge;", "*cached = used + 0;",
          "driver-registry-requests-impl-Slot-prepare", "returns-clause-balance"),
    Probe("用取消回执冒充原操作", "driver.rt",
          "return None;\n        }\n        self.registry.complete(id, result)",
          "return self.registry.complete(target, result);\n        }\n        self.registry.complete(id, result)",
          "driver-impl-Reactor-complete", "returns-then-id-ge9223372036854775808-clause-tag"),
    Probe("把过期编号交给内核取消", "driver/registry.rt",
          "return Withdrawal::Ignore;", "return Withdrawal::Submit;",
          "driver-registry-impl-Registry-cancel", "returns-else-slot-clause-action"),
    Probe("遗漏定时器反向索引", "driver/registry/requests.rt",
          "*index = pos;", "*index = 0;",
          "driver-registry-requests-impl-Requests-move_timer", "returns-clause-positions"),
    Probe("移动定时器时篡改截止时间", "driver/registry/timers.rt",
          "*place = item;", "*place = Alarm { id: item.id, at: 0 };",
          "driver-registry-timers-put", "returns-clause-placed"),
    Probe("提前唤醒未到期定时器", "driver/registry/timers.rt",
          "code >= 0 && alarm.at > now", "code >= 0 && alarm.at < now",
          "driver-registry-timers-expire", "returns-clause-due"),
    Probe("堆按截止时间倒排", "driver/registry/timers.rt",
          "self.at < other.at", "self.at > other.at",
          "driver-registry-timers-impl-Alarm-before", "returns-clause-earlier"),
)

CALLERS = (
    Probe("发送失败时取回了另一条消息", "contracts.rt",
          "e.value ≡ item", "e.value ≡ item + 1",
          "contracts-returned", "returns"),
    Probe("把截止时间间隔读成零", "contracts.rt",
          "nanos d ≡ nanos period", "nanos d ≡ 0",
          "contracts-elapsed", "returns-clause-precise"),
    Probe("合并错误后篡改根任务返回值", "contracts.rt",
          "result ≡ Ok v → v ≡ input", "result ≡ Ok v → v ≡ input + 1",
          "contracts-checked_run", "returns-clause-output"),
    Probe("非阻塞领取后再次阻塞领取", "contracts.rt",
          "ensures unique { result.0 ≡ true → result.1 ≢ true }", "ensures unique { result.0 ≡ true → result.1 ≡ true }",
          "contracts-try_then_block", "returns-clause-unique"),
    Probe("轮换优先级时落选分支也已写入", "contracts.rt",
          "(x.new ≡ x.old) × (y.new ≡ 4)", "(x.new ≡ 9) × (y.new ≡ 4)",
          "contracts-alternating", "returns-clause-writes"),
    Probe("成功构造后报告相邻线程数", "contracts.rt",
          "(n ≡ workers) × (0 < n)", "(n ≡ workers + 1) × (0 < n)",
          "contracts-configured", "returns-clause-width"),
    Probe("异步申请的许可数量错误", "contracts.rt",
          "(part.count ≡ count)", "(part.count ≡ 0)",
          "contracts-permit", "returns"),
    Probe("同一个单次通道重复领取", "contracts.rt",
          "ensures single { result.0 ≡ true → result.1 ≢ true }", "ensures single { result.0 ≡ true → result.1 ≡ true }",
          "contracts-try_twice", "returns-clause-single"),
    Probe("把只读守卫的值当成固定值", "contracts.rt",
          "result ≡ guard.now", "result ≡ 0",
          "contracts-observe", "returns"),
    Probe("落选会抹去所有已完成分支的写入", "contracts.rt",
          "((a.new ≡ a.old) ⊎ (b.new ≡ b.old))", "((a.new ≡ a.old) × (b.new ≡ b.old))",
          "contracts-interrupted", "returns-clause-progress"),
    Probe("错误声明取消读取后缓冲区已清空", "contracts.rt",
          "inr _ ↦ bytes.new ≡ bytes.old", "inr _ ↦ bytes.new ≡ []",
          "contracts-file_race", "returns"),
    Probe("阻塞领取了错误结果", "contracts.rt",
          "result ≡ Ok v → v ≡ value", "result ≡ Ok v → v ≡ 0",
          "contracts-submitted", "returns-clause-output"),
    Probe("调换两个子任务的结果", "contracts.rt",
          "values ≡ (a, b)", "values ≡ (b, a)",
          "contracts-children", "returns"),
    Probe("同一句柄二次领取", "contracts.rt",
          "result.0 ≡ true → result.1 ≡ false", "result.0 ≡ true → result.1 ≡ true",
          "contracts-read_twice", "returns-clause-once"),
    Probe("交换两个结果", "contracts.rt",
          "v ≡ (a, b)", "v ≡ (b, a)",
          "contracts-pair", "returns"),
    Probe("错误声明落选分支已写入", "contracts.rt",
          "(a.new ≡ 31) × (b.new ≡ b.old)", "(a.new ≡ 31) × (b.new ≡ 72)",
          "contracts-race", "returns"),
    Probe("错误声明超时已写入", "contracts.rt",
          "Err _ ↦ place.new ≡ place.old\n            ]", "Err _ ↦ place.new ≡ 19\n            ]",
          "contracts-bounded", "returns"),
)


WAKE = (
    Probe("把标准唤醒任务投递给原生线程", "standard.rt",
          "let external = compat::spawn(Twice(false))?", "let external = spawn(Twice(false))?",
          "nested", "spawn-external-requires-clause-ready"),
    Probe("用空操作唤醒器驱动标准根任务", "standard.rt",
          "compat::block_on(&rt, Twice(false))?", "rt.block_on(Twice(false))?",
          "run", "block_on-requires-clause-ready"),
)


STANDARD = (
    Probe("标准唤醒返回了错误输入", "standard.rt",
          "result ≡ Ok v → v ≡ value", "result ≡ Ok v → v ≡ 0",
          "standard_result", "returns-clause-returned"),
)


def check_calls(project, out, flags):
    command = ["rattle", "bodies", "--crate-name", "app"]
    for i, flag in enumerate(flags):
        if flag in ("--interface", "--codegen-interface"):
            command.extend(flags[i:i + 2])
    command.extend(["--interface", out / "nanio.rti", "--codegen-interface", out / "nanio.rtc"])
    for probe in INVALID_CALLS:
        with tempfile.TemporaryDirectory(prefix="invalid-", dir=out) as temp:
            root = Path(temp) / "tests"
            shutil.copytree(project / "tests", root)
            probe.apply(root)
            path = root / probe.path
            code = path.read_text()
            line = code.count("\n", 0, code.index(probe.mutant)) + 1
            result = subprocess.run([*command, "--output", root / "app.rtb", "--export-output", root / "app.rtg",
                                     root / "main.rt"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")
            errors = re.findall(r"^error: (.+)\n +--> (.+\.rt):([0-9]+):[0-9]+$", result.stdout, flags=re.M)
            if result.returncode != 1 or errors != [(probe.diagnostic, str(path), str(line))]:
                raise SystemExit(f"「{probe.name}」未在预期调用处被拒绝\n{result.stdout}")
            print(f"已拒绝「{probe.name}」  {probe.path} 第 {line} 行")


def failed_goals(diagnostic, proofs):
    for error in re.split(r"^error: ", diagnostic, flags=re.M)[1:]:
        target = re.match(r"`([^`]+)` has goals that its tactic doesn't prove", error)
        if target:
            for goal in re.findall(r"^    goal ([^,]+), line ", error, flags=re.M):
                yield f"{target[1]}-{goal}"
            continue
        location = re.search(r"^ +--> (.+\.antt):(\d+):\d+$", error, flags=re.M)
        if location and "`grind` found no proof" in error:
            path = Path(location[1])
            if path.parent == proofs:
                source = path.read_text().splitlines()[:int(location[2])]
                declarations = re.findall(r"^pub ([-\w!]+) \{𝓁\} :", "\n".join(source), flags=re.M)
                if declarations:
                    yield declarations[-1]
                    continue
        raise ValueError("反例触发了无关的编译错误")


def check_linear(diagnostic, root, probes, log):
    lost = set()
    for error in re.split(r"^error: ", diagnostic, flags=re.M)[1:]:
        location = re.search(r"^note: the value is at (.+\.rt):(\d+):\d+$", error, flags=re.M)
        if not error.startswith("a value that can't be dropped is lost here") or not location:
            raise SystemExit(f"线性资源反例触发了无关错误，请查看 {log}")
        lost.add((Path(location[1]), int(location[2])))
    for probe in probes:
        path = root / probe.path
        code = path.read_text()
        line = code.count("\n", 0, code.index(probe.mutant)) + 1
        if (path, line) not in lost:
            raise SystemExit(f"「{probe.name}」未在预期位置被拒绝，请查看 {log}")
        print(f"已拒绝「{probe.name}」  {probe.path} 第 {line} 行")


def check(project, out, flags, entry, probes, *, linear=False, label=None):
    app = entry != "lib.rt"
    crate = "app" if app else "nanio"
    source = "tests" if app else "src"
    module = project / "tests" if app else project
    command = ["rattle", "theorem", "--crate-name", crate, *flags]
    if app:
        command += ["--interface", out / "nanio.rti", "--codegen-interface", out / "nanio.rtc",
                    "--contracts", out / "nanio.contracts"]
    for index, option in enumerate(command.copy()):
        if option == "--contracts":
            records = Path(str(command[index + 1]) + ".records")
            if records.is_file():
                command += ["--records", records]
    for folder, option in (("specs", "--spec"), ("proofs", "--antt")):
        for path in sorted((module / folder).glob("*.antt")):
            command += [option, f"{path.name}={path}"]
    label = label or ("linear" if linear else Path(entry).stem)
    log = out / f"rejected-{label}.log"
    with tempfile.TemporaryDirectory(prefix="probe-", dir=out) as temp:
        root = Path(temp) / source
        shutil.copytree(project / source, root)
        for probe in probes:
            probe.apply(root)
        command += ["--trial", "--output", out / f"rejected-{label}.theorem",
                    root / entry]
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")
        log.write_text(result.stdout)
        if result.returncode != 1 or not re.search(r"^found \d+ errors?$", result.stdout, flags=re.M):
            raise SystemExit(f"反例未正常完成证明检查，请查看 {log}")
        if linear:
            return check_linear(result.stdout, root, probes, log)
    try:
        failed = set(failed_goals(result.stdout, module / "proofs"))
    except ValueError as error:
        raise SystemExit(f"{error}，请查看 {log}") from error
    for probe in probes:
        expected = f"{probe.function}-{probe.goal}"
        if expected not in failed:
            raise SystemExit(f"「{probe.name}」未在预期目标 {expected} 被拒绝，请查看 {log}")
        print(f"已拒绝「{probe.name}」  {expected}")


if __name__ == "__main__":
    project, out = map(Path, sys.argv[1:3])
    flags = sys.argv[3:]
    check_calls(project, out, flags)
    check(project, out, flags, "lib.rt", LINEAR, linear=True)
    check(project, out, flags, "lib.rt", LIBRARY)
    check(project, out, flags, "main.rt", CALLERS)
    check(project, out, flags, "standard.rt", WAKE, label="wake")
    check(project, out, flags, "standard.rt", STANDARD)
    count = len(LIBRARY) + len(CALLERS) + len(WAKE) + len(STANDARD)
    print(f"已核对 {len(INVALID_CALLS)} 个调用反例、{len(LINEAR)} 个线性资源反例和 {count} 个证明反例")

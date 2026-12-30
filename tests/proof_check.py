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
            raise SystemExit(f"Counterexample no longer matches source. Check {self.name} in {self.path}")
        target.write_text(source.replace(self.original, self.mutant))


@dataclass(frozen=True)
class Probe(Mutation):
    function: str
    goal: str


@dataclass(frozen=True)
class InvalidCall(Mutation):
    diagnostic: str


INVALID_CALLS = (
    InvalidCall("use a duration as a deadline", "scheduling.rt",
                "nanio::time::sleep_until(at)", "nanio::time::sleep_until(Duration::ZERO)",
                "expected `Instant`, found `Duration`"),
    InvalidCall("reuse a channel send permit", "contracts.rt",
                "slot.send(42)?;", "slot.send(42)?; slot.send(17)?;",
                "this value may have been moved"),
    InvalidCall("await a detached task", "ownership.rt",
                "drop(parent);", "parent.detach(); let _ = parent.await;",
                "this value may have been moved"),
)


LINEAR = (
    Mutation("forget unfinished tasks on shutdown", "runtime.rt",
             "prev.cancel();", "let lost_task = prev;"),
    Mutation("omit a required worker notification", "runtime.rt",
             "worker.notify(notice);\n        if self.lanes.len()",
             "let lost_notice = notice;\n        if self.lanes.len()"),
    Mutation("discard broadcast notifications", "sync/notify.rt",
             "queue.send();", "let lost_broadcast = queue;"),
    Mutation("discard the cancellation handoff", "driver.rt",
             "match reactor.registry.cancel(id) {",
             "let lost_cancel = reactor.registry.cancel(id);\n        match Withdrawal::Ignore {"),
    Mutation("discard completion handling", "driver/registry.rt",
             "match self.requests.complete(id, value) {",
             "let lost_arrival = self.requests.complete(id, value);\n        match Arrival::Stale {"),
    Mutation("omit receiver wake after an immediate send", "sync/mpsc.rt",
             "reader.send();\n        Ok(())\n    }\n\n    pub fn reserve",
             "let lost_reader = reader;\n        Ok(())\n    }\n\n    pub fn reserve"),
    Mutation("omit receiver wake after a reserved send", "sync/mpsc.rt",
             "reader.send();\n        Ok(())\n    }\n}\n\nimpl<T: Drop> Receiver",
             "let lost_permit = reader;\n        Ok(())\n    }\n}\n\nimpl<T: Drop> Receiver"),
    Mutation("omit receiver wake after an async send", "sync/mpsc.rt",
             "reader.send();\n        Poll::Ready(Ok(()))", "let lost_async = reader;\n        Poll::Ready(Ok(()))"),
    Mutation("drop the wake obligation after releasing a permit", "sync/semaphore.rt",
             "self.count = 0;\n        wakes.send();",
             "let lost_wakes = wakes;\n        self.count = 0;"),
    Mutation("ignore task control word routing", "runtime/control.rt",
             "match self.signal(cancel) {",
             "let lost_route = self.signal(cancel);\n        match Action::Finished {"),
)


LIBRARY = (
    Probe("record two reservations for one channel slot", "sync/waiters.rt",
          "let node = Node::Assigned(Grant::One(1));", "let node = Node::Assigned(Grant::One(2));",
          "sync-waiters-impl-Waiters-hold", "returns-clause-received"),
    Probe("detach a task when its handle is created", "runtime/completion.rt",
          "completion: Some(completion), submitted, consumer", "completion: None, submitted, consumer",
          "runtime-completion-impl-JoinHandle-T-P-new", "returns-clause-attached"),
    Probe("reverse biased select priority", "task.rt",
          "Select { right_first: false,", "Select { right_first: true,",
          "task-select_biased", "returns-clause-priority"),
    Probe("drop the first completed output", "task.rt",
          "self.output = Some(value);", "self.output = None;",
          "task-impl-Stored-F-put", "returns-clause-saved"),
    Probe("grant a writer only one permit", "sync/rwlock.rt",
          "self.claim(self.gate.try_acquire_many(READERS)?)", "self.claim(self.gate.try_acquire()?)",
          "sync-rwlock-impl-RwLock-T-try_write", "claim-requires-clause-access"),
    Probe("omit the cancellation refund", "sync/semaphore.rt",
          "            self.available += count;\n        }\n        self.distribute()",
          "            self.available += 0;\n        }\n        self.distribute()",
          "sync-semaphore-impl-State-cancel", "invariant_of-self"),
    Probe("lose the front reservation on mutex cancellation", "sync/mutex.rt",
          "Wake(if self.waiters.unregister(ticket).is_some() { self.waiters.one() } else { None })",
          "self.waiters.unregister(ticket); Wake(None)",
          "sync-mutex-impl-State-T-cancel", "returns-clause-successor"),
    Probe("fail to pass on capacity after sender cancellation", "sync/mpsc.rt",
          "self.reserved -= 1;\n        Self::handoff(&mut self.writers, &mut self.reserved)",
          "self.reserved -= 1;\n        Wake(None)",
          "sync-mpsc-impl-State-T-cancel", "returns-clause-successor"),
    Probe("steal reserved capacity", "sync/mpsc.rt",
          "self.values.len() < self.capacity - self.reserved", "self.values.len() < self.capacity",
          "sync-mpsc-impl-State-T-available", "returns"),
    Probe("receive channel messages in reverse order", "sync/mpsc.rt",
          "let value = self.values.pop_front()?;", "let value = self.values.pop_back()?;",
          "sync-mpsc-impl-State-T-pop", "returns-clause-first"),
    Probe("undercount the head budget by one", "sync/waiters.rt",
          "if *count > available", "if *count >= available",
          "sync-waiters-impl-Waiters-assign", "returns-then-count-available-clause-granted"),
    Probe("bypass queued mutex waiters", "sync/mutex.rt",
          "if self.waiters.occupied()", "if false",
          "sync-mutex-impl-State-T-take", "returns-clause-issued"),
    Probe("drop shared data when write lock acquisition fails", "sync/rwlock.rt",
          "slot.put(Value::Shared(shared), share);", "drop((shared, share));",
          "sync-rwlock-impl-Value-T-claim", "returns-in-Err-clause-kept"),
    Probe("lose the protected value on return", "sync/ledger.rt",
          "self.value = Some(value);", "self.value = None;",
          "sync-ledger-impl-Exclusive-T-put", "returns-clause-saved"),
    Probe("fail to pass on a single notification after cancellation", "sync/notify.rt",
          "{ self.give() } else { Wake(None) }", "{ Wake(None) } else { Wake(None) }",
          "sync-notify-impl-State-cancel", "returns-clause-refund"),
    Probe("schedule a yielding task ahead of a resumed task", "runtime/queue.rt",
          "AfterPoll::Yielded(run) => self.ready.push_back(run),",
          "AfterPoll::Yielded(run) => self.ready.push_front(run),",
          "runtime-queue-impl-Queue-next", "returns-clause-handoff"),
    Probe("omit the front wake after granting permits", "sync/semaphore.rt",
          "return Wakes::One(first);", "return Wakes::Idle;",
          "sync-semaphore-impl-State-distribute", "returns-then-not-has_waiting-clause-first"),
    Probe("reverse broadcast waiter order", "sync/waiters.rt",
          "Broadcast(wakes)\n    }", "wakes.reverse(); Broadcast(wakes)\n    }",
          "sync-waiters-impl-Waiters-broadcast", "returns-clause-sent"),
    Probe("reverse subsequent semaphore notifications", "sync/semaphore.rt",
          "Wakes::Many(first, rest)\n    }", "rest.reverse(); Wakes::Many(first, rest)\n    }",
          "sync-semaphore-impl-State-distribute", "returns-clause-sent"),
    Probe("lose the cancellation bit", "runtime/control.rt",
          "QUEUED | CANCEL", "QUEUED",
          "runtime-control-request", "returns-clause-flags"),
    Probe("resume into an adjacent slot", "runtime/control.rt",
          "Action::Restore(index, slot)\n}", "Action::Restore(index, slot.wrapping_add(1))\n}",
          "runtime-control-route", "returns-clause-located"),
    Probe("steal work from the current worker", "runtime.rt",
          "let next = index + step;", "let next = index;",
          "runtime-peer", "returns-clause-valid"),
    Probe("retrieve a task with the wrong ID", "runtime/parking.rt",
          "if run.control.id == id", "if run.control.id != id",
          "runtime-parking-impl-Parking-take", "returns-clause-matched"),
    Probe("reverse stolen task order", "runtime/queue.rt",
          "self.ready.push_front(run);", "self.ready.push_back(run);",
          "runtime-queue-impl-Queue-take_half", "loop-left-preserved"),
    Probe("wait for a task result without registering a wake", "runtime/completion.rt",
          "slot.output.subscribe(waiter);", "drop(waiter);",
          "runtime-completion-impl-Completion-T-P-poll-closure-1-FnOnce-call_once", "returns"),
    Probe("keep an obsolete wake target on registration", "output.rt",
          "*previous = waiter;", "drop(waiter);",
          "output-impl-Output-T-W-2-subscribe", "returns-clause-subscribed"),
    Probe("discard published output", "output.rt",
          "Output::Published(value) => Some(value)", "Output::Published(value) => None",
          "output-impl-Output-T-W-2-take", "returns-clause-received"),
    Probe("requeue a completed task", "runtime.rt",
          "let pending = if done { drop(job);", "let pending = if !done { drop(job);",
          "runtime-impl-Runnable-advance", "invariant_of-run"),
    Probe("consume a result without updating read ownership", "runtime/completion.rt",
          "consumer.advance(&mut slot.read);", "",
          "runtime-completion-impl-Completion-T-P-receive", "returns-clause-taken"),
    Probe("forget a previous registration on repoll", "driver/operation.rt",
          "return ticket.driver.check(ticket.id, signal, &mut self.transfer);",
          "self.registration = Registration::Fresh; return Ok(None);",
          "driver-operation-impl-Io-a-check", "returns-in-Waiting-clause-retained"),
    Probe("reuse the first slot ID for a new request", "driver/registry/requests.rt",
          "let id = first_id(key);", "let id = first_id(0);",
          "driver-registry-requests-impl-Requests-reserve", "returns-clause-fresh"),
    Probe("ignore the generation of a late completion", "driver/registry/requests.rt",
          "if slot.id != id || !matches!(slot.status, Status::Waiting(_, _) | Status::Abandoned(_))",
          "if !matches!(slot.status, Status::Waiting(_, _) | Status::Abandoned(_))",
          "driver-registry-requests-impl-Requests-complete", "returns-clause-route"),
    Probe("release references early on request abandonment", "driver/registry/requests.rt",
          "slot.status = Status::Abandoned(keep);", "slot.status = Status::Abandoned(None);",
          "driver-registry-requests-impl-Requests-abandon", "returns-clause-held"),
    Probe("exclude buffer packets from the cache budget", "driver/registry/requests.rt",
          "*cached = used + self.charge;", "*cached = used + 0;",
          "driver-registry-requests-impl-Slot-prepare", "returns-clause-balance"),
    Probe("treat a cancel acknowledgement as the original completion", "driver.rt",
          "return None;\n        }\n        self.registry.complete(id, result)",
          "return self.registry.complete(target, result);\n        }\n        self.registry.complete(id, result)",
          "driver-impl-Reactor-complete", "returns-then-id-ge9223372036854775808-clause-tag"),
    Probe("submit a stale ID for kernel cancellation", "driver/registry.rt",
          "return Withdrawal::Ignore;", "return Withdrawal::Submit;",
          "driver-registry-impl-Registry-cancel", "returns-else-slot-clause-action"),
    Probe("omit the reverse timer index", "driver/registry/requests.rt",
          "*index = pos;", "*index = 0;",
          "driver-registry-requests-impl-Requests-move_timer", "returns-clause-positions"),
    Probe("change a timer deadline during relocation", "driver/registry/timers.rt",
          "*place = item;", "*place = Alarm { id: item.id, at: 0 };",
          "driver-registry-timers-put", "returns-clause-placed"),
    Probe("wake a timer before it is due", "driver/registry/timers.rt",
          "code >= 0 && alarm.at > now", "code >= 0 && alarm.at < now",
          "driver-registry-timers-expire", "returns-clause-due"),
    Probe("reverse deadline heap order", "driver/registry/timers.rt",
          "self.at < other.at", "self.at > other.at",
          "driver-registry-timers-impl-Alarm-before", "returns-clause-earlier"),
)

CALLERS = (
    Probe("recover a different message after send failure", "contracts.rt",
          "e.value ≡ item", "e.value ≡ item + 1",
          "contracts-returned", "returns"),
    Probe("read the deadline interval as zero", "contracts.rt",
          "nanos d ≡ nanos period", "nanos d ≡ 0",
          "contracts-elapsed", "returns-clause-precise"),
    Probe("change the root result while flattening errors", "contracts.rt",
          "result ≡ Ok v → v ≡ input", "result ≡ Ok v → v ≡ input + 1",
          "contracts-checked_run", "returns-clause-output"),
    Probe("block for a result after taking it without blocking", "contracts.rt",
          "ensures unique { result.0 ≡ true → result.1 ≢ true }", "ensures unique { result.0 ≡ true → result.1 ≡ true }",
          "contracts-try_then_block", "returns-clause-unique"),
    Probe("claim the losing branch wrote during rotating select", "contracts.rt",
          "(x.new ≡ x.old) × (y.new ≡ 4)", "(x.new ≡ 9) × (y.new ≡ 4)",
          "contracts-alternating", "returns-clause-writes"),
    Probe("report the wrong worker count after construction", "contracts.rt",
          "(n ≡ workers) × (0 < n)", "(n ≡ workers + 1) × (0 < n)",
          "contracts-configured", "returns-clause-width"),
    Probe("request the wrong number of permits asynchronously", "contracts.rt",
          "(part.count ≡ count)", "(part.count ≡ 0)",
          "contracts-permit", "returns"),
    Probe("receive twice from the same oneshot", "contracts.rt",
          "ensures single { result.0 ≡ true → result.1 ≢ true }", "ensures single { result.0 ≡ true → result.1 ≡ true }",
          "contracts-try_twice", "returns-clause-single"),
    Probe("assume a fixed value in a read guard", "contracts.rt",
          "result ≡ guard.now", "result ≡ 0",
          "contracts-observe", "returns"),
    Probe("assume cancellation erases writes from completed branches", "contracts.rt",
          "((a.new ≡ a.old) ⊎ (b.new ≡ b.old))", "((a.new ≡ a.old) × (b.new ≡ b.old))",
          "contracts-interrupted", "returns-clause-progress"),
    Probe("claim a cancelled read cleared its buffer", "contracts.rt",
          "inr _ ↦ bytes.new ≡ bytes.old", "inr _ ↦ bytes.new ≡ []",
          "contracts-file_race", "returns"),
    Probe("take an incorrect result from a blocking join", "contracts.rt",
          "result ≡ Ok v → v ≡ value", "result ≡ Ok v → v ≡ 0",
          "contracts-submitted", "returns-clause-output"),
    Probe("swap the results of two child tasks", "contracts.rt",
          "values ≡ (a, b)", "values ≡ (b, a)",
          "contracts-children", "returns"),
    Probe("take a handle result twice", "contracts.rt",
          "result.0 ≡ true → result.1 ≡ false", "result.0 ≡ true → result.1 ≡ true",
          "contracts-read_twice", "returns-clause-once"),
    Probe("swap paired outputs", "contracts.rt",
          "v ≡ (a, b)", "v ≡ (b, a)",
          "contracts-pair", "returns"),
    Probe("claim the losing branch wrote", "contracts.rt",
          "(a.new ≡ 31) × (b.new ≡ b.old)", "(a.new ≡ 31) × (b.new ≡ 72)",
          "contracts-race", "returns"),
    Probe("claim a timed out branch wrote", "contracts.rt",
          "Err _ ↦ place.new ≡ place.old\n            ]", "Err _ ↦ place.new ≡ 19\n            ]",
          "contracts-bounded", "returns"),
)


WAKE = (
    Probe("route a standard waker task to a native worker", "standard.rt",
          "let external = compat::spawn(Twice(false))?", "let external = spawn(Twice(false))?",
          "nested", "spawn-external-requires-clause-ready"),
    Probe("poll the standard root with a no-op waker", "standard.rt",
          "compat::block_on(&rt, Twice(false))?", "rt.block_on(Twice(false))?",
          "run", "block_on-requires-clause-ready"),
)


STANDARD = (
    Probe("return the wrong standard waker input", "standard.rt",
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
                raise SystemExit(f"Expected rejection at the call site for {probe.name}\n{result.stdout}")
            print(f"Rejected {probe.name} in {probe.path} at line {line}")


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
        raise ValueError("Counterexample triggered an unrelated compiler error")


def check_linear(diagnostic, root, probes, log):
    lost = set()
    for error in re.split(r"^error: ", diagnostic, flags=re.M)[1:]:
        location = re.search(r"^note: the value is at (.+\.rt):(\d+):\d+$", error, flags=re.M)
        if not error.startswith("a value that can't be dropped is lost here") or not location:
            raise SystemExit(f"Linear resource counterexample triggered an unrelated error. See {log}")
        lost.add((Path(location[1]), int(location[2])))
    for probe in probes:
        path = root / probe.path
        code = path.read_text()
        line = code.count("\n", 0, code.index(probe.mutant)) + 1
        if (path, line) not in lost:
            raise SystemExit(f"Expected rejection at the target location for {probe.name}. See {log}")
        print(f"Rejected {probe.name} in {probe.path} at line {line}")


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
            raise SystemExit(f"Counterexample proof check did not complete. See {log}")
        if linear:
            return check_linear(result.stdout, root, probes, log)
    try:
        failed = set(failed_goals(result.stdout, module / "proofs"))
    except ValueError as error:
        raise SystemExit(f"{error}. See {log}") from error
    for probe in probes:
        expected = f"{probe.function}-{probe.goal}"
        if expected not in failed:
            raise SystemExit(f"Expected rejection of {probe.name} at {expected}. See {log}")
        print(f"Rejected {probe.name} at {expected}")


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
    print(f"Checked {len(INVALID_CALLS)} invalid calls, {len(LINEAR)} linear resource counterexamples and {count} proof counterexamples")

import argparse
import csv
import hashlib
from functools import cache
import itertools
import json
import mmap
import os
import platform
import random
import re
import select
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = (ROOT / os.getenv("BUILD_DIR", "build") / "bench").resolve()
BINS = {"nanio": OUT / "rattle/nanio", "tokio": OUT / "tokio", "tokio-ring": OUT / "tokio-ring"}
TIMEOUT = 60
MIB = 1024 * 1024
CPU_KINDS = ("spawn", "chain", "yield", "mutex", "mpsc", "pingpong", "timer", "mpsc_work", "mpsc_heavy", "rwlock", "semaphore", "oneshot", "select", "join", "timeout")


@dataclass(frozen=True)
class Case:
    name: str
    kind: str
    lanes: int
    iters: int
    warmup: int
    size: int = 1
    before: bool = False

    @property
    def engines(self):
        engines = ["nanio", "tokio"]
        if self.kind == "read":
            engines.append("tokio-ring")
        if self.before:
            engines.append("before")
        return engines

    @property
    def unit(self):
        if self.kind == "parked":
            return "B/task"
        if self.kind in ("read", "write") or self.kind == "tcp" and self.size >= 1024:
            return "MiB/s"
        if self.kind == "timer":
            return "us/sleep"
        return "req/s" if self.kind == "tcp" else "ops/s"


CASES = [
    Case("spawn", "spawn", 4096, 64, 8),
    Case("chain", "chain", 1, 32768, 4096),
    Case("chain_long", "chain", 1, 524288, 32768),
    Case("yield", "yield", 128, 4096, 512),
    Case("mutex", "mutex", 32, 16384, 2048),
    Case("mpsc", "mpsc", 4, 65536, 8192, 8),
    Case("mpsc_work", "mpsc_work", 4, 16384, 2048, 8),
    Case("mpsc_heavy", "mpsc_heavy", 4, 2048, 256, 8),
    Case("rwlock", "rwlock", 8, 8192, 1024),
    Case("semaphore", "semaphore", 8, 8192, 1024),
    Case("oneshot", "oneshot", 8, 16384, 2048),
    Case("select", "select", 8, 8192, 1024),
    Case("join", "join", 8, 8192, 1024),
    Case("timeout", "timeout", 8, 8192, 1024),
    Case("pingpong", "pingpong", 1, 32768, 4096, 8),
    Case("read4k", "read", 1, 32768, 2048, 4096),
    Case("read64k", "read", 1, 4096, 512, 65536),
    Case("read64k_x8", "read", 8, 2048, 256, 65536),
    Case("read128k_x16", "read", 16, 256, 64, 131072),
    Case("write64k", "write", 1, 512, 64, 65536),
    Case("sleep1", "timer", 1, 256, 16),
    Case("sleep64", "timer", 64, 128, 16),
    Case("tcp64", "tcp", 1, 16384, 1024, 64),
    Case("tcp64_x16", "tcp", 16, 4096, 256, 64),
    Case("tcp4k_x32", "tcp", 32, 1024, 128, 4096),
    Case("tcp64k_x8", "tcp", 8, 2048, 128, 65536),
    Case("parked", "parked", 50000, 1, 1),
    Case("parked4k", "parked", 8192, 1, 1, 4096),
]
FIELDS = [
    "round", "workers", "name", "engine", "position", "lanes", "iterations", "warmup",
    "bytes", "elapsed_ns", "check", "warm_check", "value", "unit", "latencies",
    "p50_ns", "p95_ns", "p99_ns", "max_ns", "early", "client_cpu_ns",
    "idle_kib", "parked_kib", "idle_threads", "parked_threads",
]


def cpulist(text):
    cpus = set()
    for part in text.strip().split(","):
        ends = [int(v) for v in part.split("-")]
        cpus.update(range(ends[0], ends[-1] + 1))
    return cpus


def core_groups(cpus, root=Path("/sys/devices/system/cpu")):
    available = set(cpus)
    groups = []
    seen = set()
    for cpu in sorted(available):
        if cpu in seen:
            continue
        try:
            siblings = cpulist((root / f"cpu{cpu}/topology/thread_siblings_list").read_text()) & available
        except (OSError, ValueError):
            return []
        if cpu not in siblings or not siblings.isdisjoint(seen):
            return []
        groups.append(sorted(siblings))
        seen.update(siblings)
    return groups


def physical_cpus(cpus):
    groups = core_groups(cpus)
    return [group[0] for group in groups] if len(groups) > 1 else sorted(cpus)


def cpu_groups(server, client):
    available = os.sched_getaffinity(0)
    cores = Path("/sys/devices/cpu_core/cpus")
    pool = sorted(available & cpulist(cores.read_text())) if cores.exists() else []
    atoms = Path("/sys/devices/cpu_atom/cpus")
    efficiency = sorted(available & cpulist(atoms.read_text())) if atoms.exists() else []
    if server is None and client is None:
        pool = physical_cpus(pool)
        efficiency = physical_cpus(efficiency)
        if len(pool) >= 8 and len(efficiency) >= 8 and set(pool).isdisjoint(efficiency):
            return pool[2:8], efficiency
        if len(pool) < 4:
            pool = physical_cpus(available)
        split = min(3, max(1, len(pool) // 2 - 1))
        server, client = set(pool[split:8]), set(pool[:split])
    elif server and client:
        server, client = cpulist(server), cpulist(client)
    else:
        raise ValueError("请同时指定运行时和客户端 CPU")
    if not (server and client and server.isdisjoint(client) and server | client <= available):
        raise ValueError("CPU 集合需非空、可用且互不重叠")
    return sorted(server), sorted(client)


def command(program, cpus):
    return ["taskset", "-c", ",".join(map(str, cpus)), str(program)]


def arguments(case, workers):
    env = os.environ.copy()
    for key in ["NANIO_LOG", "TOKIO_WORKER_THREADS", "TOKIO_DISABLE_IO_URING"]:
        env.pop(key, None)
    env.update(CASE=case.kind, LANES=str(case.lanes), ITERS=str(case.iters), BYTES=str(case.size),
               WARMUP=str(case.warmup), WORKERS=str(workers))
    return env


def invoke(cmd, cwd, env):
    proc = subprocess.run(cmd, env=env, cwd=cwd, timeout=TIMEOUT, capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError(f"{cmd[-1]} 退出码 {proc.returncode}，{proc.stderr.strip()}")
    return proc.stdout


def response(proc):
    if not select.select([proc.stdout], [], [], TIMEOUT)[0]:
        raise TimeoutError("等待测试进程响应超时")
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("测试进程提前结束")
    return line.strip()


def snapshot(pid):
    time.sleep(0.05)
    base = Path("/proc") / str(pid)
    rss = re.search(r"^Rss:\s+(\d+)", (base / "smaps_rollup").read_text(), re.M)
    threads = re.search(r"^Threads:\s+(\d+)", (base / "status").read_text(), re.M)
    return int(rss[1]), int(threads[1])


def interact(cmd, cwd, env, case, client):
    with tempfile.TemporaryFile(mode="w+") as errors, subprocess.Popen(
        cmd, env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, text=True
    ) as proc:
        try:
            if case.kind == "tcp":
                env["PORT"] = str(int(response(proc)))
                result = invoke(command(OUT / "client", client), cwd, env)
            else:
                result = {}
                for stage in ("idle", "parked"):
                    if response(proc) != stage:
                        raise ValueError(f"内存测量阶段不符，预期 {stage}")
                    result[stage + "_kib"], result[stage + "_threads"] = snapshot(proc.pid)
                    proc.stdin.write("go\n")
                    proc.stdin.flush()
                result["value"] = (result["parked_kib"] - result["idle_kib"]) * 1024 / case.lanes
                result["unit"] = case.unit
            status = proc.wait(timeout=TIMEOUT)
            if status:
                raise RuntimeError(f"服务进程退出码 {status}")
            return result
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            errors.seek(0)
            if message := errors.read().strip():
                print(message, flush=True)


def parse(text, case, checks):
    header, *samples = text.splitlines()
    elapsed, check, warm_check, *extra = map(int, header.split())
    if elapsed <= 0 or (check, warm_check) != checks:
        raise ValueError(f"{case.name} 校验失败，实测 {header}，期望 {checks}")
    times = sorted(map(int, samples))
    total = case.lanes * case.iters
    expected = total if case.kind in ("timer", "tcp") else 0
    if len(times) != expected or len(extra) != int(case.kind == "tcp"):
        raise ValueError(f"{case.name} 的延迟样本数量或字段错误")
    if (times and times[0] < 0) or (extra and extra[0] < 0):
        raise ValueError(f"{case.name} 的延迟或 CPU 时间为负数")
    value = total * 1e9 / elapsed
    if case.unit == "MiB/s":
        value *= case.size / MIB
    row = dict(elapsed_ns=elapsed, check=check, warm_check=warm_check, unit=case.unit)
    if times:
        for p in (50, 95, 99):
            row[f"p{p}_ns"] = times[(p * len(times) - 1) // 100]
        row.update(latencies=len(times), max_ns=times[-1])
        if case.kind == "timer":
            row["early"] = sum(t < 1000000 for t in times)
            value = row["p50_ns"] / 1000
        else:
            row["client_cpu_ns"] = extra[0]
    row["value"] = value
    return row


def prepare(cwd, cases, seed):
    size = max([32 * 4096] + [max(c.iters, c.warmup) * c.size for c in cases if c.kind == "read"])
    for case in cases:
        if case.kind in ("mpsc_work", "mpsc_heavy"):
            for n in (case.iters, case.warmup):
                checksum(case, n, b"")
    rng = random.Random(seed)
    with (cwd / "input.bin").open("wb") as stream:
        for offset in range(0, size, MIB):
            stream.write(rng.randbytes(min(MIB, size - offset)))
        stream.flush()
        os.fsync(stream.fileno())
    with (cwd / "input.bin").open("rb") as stream:
        block = stream.read(65536)
    (cwd / "seed.bin").write_bytes(block)
    return block


@cache
def work_sum(count, rounds):
    mask = (1 << 64) - 1
    total = 0
    for seed in range(1, count + 1):
        n = seed
        for _ in range(rounds):
            n = (((n << 7) | (n >> 57)) + n + 1) & mask
        total += n
    return total & mask


def checksum(case, count, data):
    total = count * case.lanes
    match case.kind:
        case "mpsc" | "chain" | "pingpong":
            return total * (total + 1) // 2
        case "mpsc_work":
            return work_sum(total, 256)
        case "mpsc_heavy":
            return work_sum(total, 4096)
        case "spawn":
            return total * (case.lanes + 1) // 2
        case "write":
            return total * case.size
        case "read":
            end = case.size * count
            return case.lanes * (sum(data[:end:case.size]) + sum(data[case.size - 1:end:case.size]))
        case _:
            return total


def measure(engine, case, workers, cwd, block, server, client):
    output = cwd / "output.bin"
    if case.kind == "write":
        output.unlink(missing_ok=True)
    counts = (case.iters, case.warmup)
    if case.kind == "read":
        length = max(counts) * case.size
        with (cwd / "input.bin").open("rb") as stream:
            with mmap.mmap(stream.fileno(), length, access=mmap.ACCESS_READ) as mapping:
                mapping[::mmap.PAGESIZE]
                checks = tuple(checksum(case, count, mapping) for count in counts)
    else:
        checks = tuple(checksum(case, count, b"") for count in counts)
    env = arguments(case, workers)
    cmd = command(BINS[engine], server)
    if case.kind in ("tcp", "parked"):
        text = interact(cmd, cwd, env, case, client)
        if case.kind == "parked":
            return text
    else:
        text = invoke(cmd, cwd, env)
    row = parse(text, case, checks)
    if case.kind == "write":
        with output.open("rb") as stream:
            if any(stream.read(case.size) != block for _ in range(case.iters)) or stream.read(1):
                raise ValueError("写入文件内容或长度不符")
        output.unlink()
    return row


def verify_backends(cwd, server):
    tracer = shutil.which("strace")
    if not tracer:
        tracer = subprocess.check_output(["guix", "build", "strace"], text=True).strip() + "/bin/strace"
    case = Case("probe", "read", 1, 32, 4, 4096)
    trace = cwd / "trace"
    result = {}
    for name, program in BINS.items():
        cmd = command(tracer, server) + ["-o", str(trace), "-f", "-qq", "-yy", "-e",
            "trace=io_uring_setup,io_uring_enter,read,pread64", str(program)]
        with (cwd / "input.bin").open("rb") as stream:
            data = stream.read(case.iters * case.size)
        checks = tuple(checksum(case, count, data) for count in (case.iters, case.warmup))
        parse(invoke(cmd, cwd, arguments(case, 4)), case, checks)
        calls = trace.read_text()
        reads = len(re.findall(r"\b(?:read|pread64)\(\d+<[^>]*input\.bin>", calls))
        enters = calls.count("io_uring_enter(")
        if name == "tokio":
            if reads < case.iters + case.warmup or enters:
                raise RuntimeError(f"{name} 未观察到常规文件读取")
        elif reads or enters < case.iters + case.warmup:
            raise RuntimeError(f"{name} 未观察到预期的 io_uring 文件读取")
        result[name] = dict(input_reads=reads, io_uring_enter=enters)
    return result


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest_files(files):
    sources = hashlib.sha256()
    for path in sorted(files):
        sources.update(str(path.relative_to(ROOT)).encode() + b"\0" + path.read_bytes() + b"\0")
    return sources.hexdigest()


def workload_digest(folder=ROOT / "bench"):
    digest = hashlib.sha256()
    for path in sorted(folder.glob("*.rt")):
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def source_digest():
    folders = ("src", "ffi", "dispatch", "proofs", "specs", "examples/proofs", "bench")
    files = [p for path in folders for p in (ROOT / path).rglob("*")
             if p.suffix in {".rt", ".antt", ".c", ".rs", ".toml", ".lock"} and "target" not in p.parts]
    files.extend(ROOT / p for p in ("tools/build.sh", "tools/verify-std.sh", "bench/build.sh", "ffi/assumptions.txt"))
    return digest_files(files)


def check_build(directory, artifacts):
    manifest = directory / "binaries.sha256"
    if not manifest.is_file():
        raise RuntimeError(f"缺少构建记录 {manifest}，请重新构建性能测试")
    expected = manifest.read_text().splitlines()
    actual = [f"{hashlib.sha256((directory / p).read_bytes()).hexdigest()}  {p}" for p in artifacts]
    if actual != expected:
        raise RuntimeError(f"构建产物和记录不匹配，请重新构建 {directory}")


def metadata(server, client, cases, args):
    digest = source_digest()
    record = OUT / "source.sha256"
    if not record.exists() or record.read_text().strip() != digest:
        raise RuntimeError("测试程序尚未构建或源码已变更，请先运行 make bench-build")
    check_build(OUT, ("tokio", "tokio-ring", "client", "rattle/nanio", "rattle/nanio.axioms", "rattle/nanio.verdict"))
    if args.before:
        check_build(OUT / "previous", ("nanio", "nanio.axioms", "nanio.verdict", "revision.txt", "entry.txt"))
    cpuinfo = Path("/proc/cpuinfo").read_text()
    rust = (OUT / "rustc.txt").read_text().splitlines()
    gov = Path(f"/sys/devices/system/cpu/cpu{server[0]}/cpufreq/scaling_governor")
    lock = (ROOT / "bench/tokio/Cargo.lock").read_text()
    revision = ""
    if shutil.which("git"):
        revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = bool(revision and subprocess.check_output(
        ["git", "status", "--porcelain", "--", "src", "ffi", "dispatch", "proofs", "specs", "tools",
         "examples/proofs", "bench/*.rt", "bench/*.py", "bench/*.sh", "bench/tokio/src", "bench/tokio/Cargo.*"], cwd=ROOT
    ))
    previous = OUT / "previous"
    return dict(
        revision=revision, runtime_modified=dirty, source_sha256=digest,
        runner_sha256=digest_files(ROOT / "bench" / f for f in ("run.py", "report.py", "costs.py", "baseline.sh")),
        workload_sha256=workload_digest(),
        before_revision=(previous / "revision.txt").read_text().strip() if args.before else "",
        before_entry=(previous / "entry.txt").read_text().strip() if args.before else "",
        started=stamp(), kernel=platform.release(), cpu=re.search(r"model name\s+: (.+)", cpuinfo)[1],
        governor=gov.read_text().strip() if gov.exists() else "unknown",
        server_cpus=server, client_cpus=client, cpu_siblings=core_groups(os.sched_getaffinity(0)),
        workers=args.workers, rounds=args.rounds, seed=args.seed,
        fs=subprocess.check_output(["stat", "-f", "-c", "%T", OUT], text=True).strip(),
        rustc=rust[0], cargo=rust[-1], tokio=re.search('name = "tokio"\nversion = "(.+)"', lock)[1],
        binaries={key: {"bytes": f.stat().st_size, "sha256": hashlib.sha256(f.read_bytes()).hexdigest()}
                  for key, f in {**BINS, "client": OUT / "client"}.items()},
        report_core_usage=True, cases=[asdict(c) for c in cases], cpu_cases=[c.name for c in cases if c.kind in CPU_KINDS],
        load_start=os.getloadavg(),
        toolchain=(OUT / "toolchain.txt").read_text().strip().splitlines(),
    )


def schedule(cases, workers, rounds, seed):
    rng = random.Random(seed)
    groups = list(itertools.product(cases, workers))
    rotations = {}
    for trial in range(1, rounds + 1):
        rng.shuffle(groups)
        for case, n in groups:
            queue = rotations.setdefault((case, n), [])
            if not queue:
                queue.extend(itertools.permutations(case.engines))
                rng.shuffle(queue)
            yield trial, case, n, queue.pop()


def affinity_plan(meta, case):
    servers = meta["server_cpus"]
    seed = meta["seed"] + 1
    rng = random.Random(seed)
    cpus = servers.copy()
    widths = range(1, len(servers) + 1)
    previous = 0
    for trial, _, width, order in schedule([case], widths, meta["rounds"], seed):
        if trial != previous:
            if (trial - 1) % len(servers) == 0:
                rng.shuffle(cpus)
            else:
                cpus = cpus[1:] + cpus[:1]
            previous = trial
        for engine in order:
            yield trial, sorted(cpus[:width]), engine


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=18)
    parser.add_argument("--seed", type=int, default=20261224)
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 4])
    parser.add_argument("--before", action="store_true")
    parser.add_argument("--server-cpus")
    parser.add_argument("--client-cpus")
    parser.add_argument("--out", type=Path, default=OUT / "results")
    parser.add_argument("--cases", nargs="+", choices=[c.name for c in CASES])
    args = parser.parse_args()
    if args.rounds < 1 or not all(1 <= n <= 256 for n in args.workers) or len(set(args.workers)) != len(args.workers):
        parser.error("轮数必须为正，工作线程数应为 1 到 256 且不能重复")
    cases = [c for c in CASES if args.cases is None or c.name in args.cases]
    if args.before:
        previous = OUT / "previous"
        record = previous / "workload.sha256"
        if not record.exists() or record.read_text().strip() != workload_digest():
            parser.error("对照版本未构建或测试负载已变化，请使用 make bench-compare")
        BINS["before"] = previous / "nanio"
        cases = [replace(c, before=True) for c in cases]
    server, client = cpu_groups(args.server_cpus, args.client_cpus)
    args.out.mkdir(parents=True, exist_ok=True)
    print(f"运行时 CPU {server}，客户端 CPU {client}，每组 {args.rounds} 轮", flush=True)
    meta = metadata(server, client, cases, args)
    with tempfile.TemporaryDirectory(prefix="fixture-", dir=OUT) as work:
        cwd = Path(work)
        block = prepare(cwd, cases, args.seed)
        meta["probe"] = verify_backends(cwd, server)
        for old in ("cpu.csv", "affinity.csv", "report.md", "summary.csv", "throughput.svg"):
            (args.out / old).unlink(missing_ok=True)
        meta_path = args.out / "environment.json"
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
        print(f"文件读取路径已核对，{meta['probe']}", flush=True)
        with (args.out / "rounds.csv").open("w", newline="") as stream:
            writer = csv.DictWriter(stream, FIELDS, lineterminator="\n")
            writer.writeheader()
            for trial, case, n, order in schedule(cases, args.workers, args.rounds, args.seed):
                values = []
                for pos, engine in enumerate(order, 1):
                    row = measure(engine, case, n, cwd, block, server, client)
                    row.update(round=trial, workers=n, name=case.name, engine=engine, position=pos,
                               lanes=case.lanes, iterations=case.iters, warmup=case.warmup, bytes=case.size)
                    writer.writerow(row)
                    stream.flush()
                    values.append(f"{engine}={row['value']:.2f}")
                print(f"第 {trial} 轮，线程 {n}，{case.name} {' '.join(values)} {case.unit}", flush=True)
    meta.update(finished=stamp(), load_end=os.getloadavg())
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()

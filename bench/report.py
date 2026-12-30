import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import median, quantiles

import charts
from charts import NAMES
from run import MIB, OUT, Case, affinity_plan, checksum, schedule

ENGINES = ("nanio", "tokio")
GROUPS = {
    "Tasks and futures": ("spawn", "chain", "yield", "join", "select", "timeout"),
    "Synchronization": ("mutex", "rwlock", "semaphore", "notify"),
    "Channels": ("mpsc", "reserve", "mpsc_work", "mpsc_heavy", "oneshot", "pingpong"),
    "Files": ("read", "write"),
    "Loopback TCP": ("tcp",),
}


def quartiles(values):
    if len(values) == 1:
        return values * 3
    return quantiles(values, n=4, method="inclusive")


def load(directory):
    meta = json.loads((directory / "environment.json").read_text())
    if "finished" not in meta:
        raise ValueError("Main run is incomplete")
    if "extras_finished" in meta and not meta["extras_finished"]:
        raise ValueError("CPU or affinity run is incomplete")
    cases = [Case(**c) for c in meta["cases"]]
    if (meta["rounds"] < 1 or not cases or not meta["workers"]
            or len(cases) != len({case.name for case in cases})
            or len(meta["workers"]) != len(set(meta["workers"]))):
        raise ValueError("Invalid benchmark groups")
    if not set(meta["server_cpus"]).isdisjoint(meta["client_cpus"]):
        raise ValueError("Server and client CPU sets overlap")
    data = defaultdict(list)
    read_checks = {}
    with (directory / "rounds.csv").open(newline="") as stream:
        rows = iter(csv.DictReader(stream))
        for trial, case, n, order in schedule(cases, meta["workers"], meta["rounds"], meta["seed"]):
            checks = set()
            for position, engine in enumerate(order, 1):
                row = next(rows, None)
                if row is None:
                    raise ValueError("Incomplete trial data")
                values = (int(row["round"]), row["name"], int(row["workers"]), row["engine"], int(row["position"]))
                if values != (trial, case.name, n, engine, position):
                    raise ValueError(f"Unexpected trial order or group {values}")
                config = tuple(int(row[k]) for k in ("lanes", "iterations", "warmup", "bytes"))
                if config != (case.lanes, case.iters, case.warmup, case.size) or row["unit"] != case.unit:
                    raise ValueError(f"Workload mismatch for {values}")
                checks.add((row["check"], row["warm_check"]))
                if case.kind == "parked":
                    if min(int(row[k]) for k in ("idle_threads", "parked_threads", "idle_kib")) <= 0:
                        raise ValueError("Invalid memory snapshot")
                    value = (int(row["parked_kib"]) - int(row["idle_kib"])) * 1024 / case.lanes
                else:
                    if case.kind != "read" and any(int(row[key]) != checksum(case, count, b"") for key, count in
                                                    (("check", case.iters), ("warm_check", case.warmup))):
                        raise ValueError(f"Checksum mismatch for {values}")
                    count = case.lanes * case.iters
                    elapsed = int(row["elapsed_ns"])
                    if elapsed <= 0:
                        raise ValueError(f"Invalid timing for {values}")
                    value = count * 1e9 / elapsed
                    if case.unit == "MiB/s":
                        value *= case.size / MIB
                    if case.kind in ("timer", "tcp"):
                        percentiles = [int(row[k]) for k in ("p50_ns", "p95_ns", "p99_ns", "max_ns")]
                        if int(row["latencies"]) != count or min(percentiles) < 0 or sorted(percentiles) != percentiles:
                            raise ValueError(f"Invalid latency percentiles for {values}")
                    if case.kind == "read":
                        pair = (int(row["check"]), int(row["warm_check"]))
                        if min(pair) < 0 or read_checks.setdefault(case.name, pair) != pair:
                            raise ValueError(f"Inconsistent read checksums for {case.name}")
                    if case.kind == "tcp" and int(row["client_cpu_ns"]) < 0:
                        raise ValueError("Negative TCP client CPU time")
                    if case.kind == "timer":
                        if not 0 <= int(row["early"]) <= count:
                            raise ValueError(f"Invalid early wake count for {values}")
                        value = int(row["p50_ns"]) / 1000
                if not math.isclose(float(row["value"]), value) or value <= 0:
                    raise ValueError(f"Metric mismatch for {values}")
                data[case.name, n, engine].append(row)
            if len(checks) != 1:
                raise ValueError(f"Checksums differ between engines for {case.name}")
        if next(rows, None):
            raise ValueError("Unexpected extra trials")
    return meta, cases, data


def summary(meta, cases, data):
    table = {}

    def series(case, n, engine, field):
        return [float(r[field]) for r in data[case.name, n, engine] if r[field]]

    for case in cases:
        for n in meta["workers"]:
            for engine in case.engines:
                vals = series(case, n, engine, "value")
                q1, mid, q3 = quartiles(vals)
                row = dict(name=case.name, workers=n, engine=engine, unit=case.unit, rounds=len(vals),
                           q1=q1, median=mid, q3=q3)
                for key in ["elapsed_ns", "p50_ns", "p95_ns", "p99_ns", "idle_kib", "parked_kib",
                            "idle_threads", "parked_threads"]:
                    numbers = series(case, n, engine, key)
                    row[key] = median(numbers) if numbers else ""
                early = series(case, n, engine, "early")
                row["early_total"] = int(sum(early)) if early else ""
                baseline = series(case, n, "tokio", "value")
                ratios = [a / b for a, b in zip(vals, baseline, strict=True)]
                row["ratio_q1"], row["ratio_median"], row["ratio_q3"] = quartiles(ratios)
                table[case.name, n, engine] = row
    return table


def number(value):
    if value >= 1000000:
        return f"{value / 1000000:.3f} M"
    if value >= 10000:
        return f"{value:,.0f}"
    return f"{value:,.1f}"


def cost_table(directory, meta, cases):
    path = directory / "cpu.csv"
    if not path.exists():
        if meta.get("cpu_rounds"):
            raise ValueError("Missing CPU samples")
        return []
    with path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    workloads = [c for c in cases if c.name in meta["cpu_cases"]]
    groups = defaultdict(list)
    rounds = meta["cpu_rounds"]
    expected = ((trial, c, n, e)
                for trial, c, n, engines in schedule(workloads, meta["workers"], rounds, meta["seed"])
                for e in engines)
    for row, (trial, c, n, engine) in zip(rows, expected, strict=True):
        if (int(row["round"]), row["name"], int(row["workers"]), row["engine"]) != (trial, c.name, n, engine):
            raise ValueError("Unexpected CPU trial order or group")
        ops = c.lanes * (c.iters + c.warmup)
        user, system = float(row["user_s"]), float(row["system_s"])
        cpu = user + system
        if (not math.isfinite(cpu) or cpu <= 0 or min(user, system) < 0 or int(row["ops"]) != ops
                or not math.isclose(cpu * 1e9 / ops, float(row["cpu_ns_per_op"]))):
            raise ValueError("Invalid CPU workload or timing")
        wall = float(row["wall_s"])
        if not math.isfinite(wall) or wall <= 0 or not math.isclose(cpu / wall, float(row["cpu_cores"])):
            raise ValueError("Invalid core usage")
        if min(int(row["voluntary"]), int(row["involuntary"])) < 0:
            raise ValueError("Invalid context switch count")
        groups[c.name, n, engine].append((cpu * 1e9 / ops, int(row["voluntary"]) * 1000 / ops, cpu / wall))
    chart = []
    lines = ["", "## CPU cost", "",
             f"Each cell is the median of {rounds} separate runs. Process CPU time includes startup, warmup and teardown. "
             "Counts include warmup operations. Cores equal total CPU time divided by wall time. "
             "Switches count voluntary context switches per 1,000 operations. [CPU samples](cpu.csv)", "",
             "![CPU nanoseconds per operation](cpu.svg)", "",
             "| Workload | Workers | nanio ns/op | Tokio ns/op | nanio switches | Tokio switches | nanio cores | Tokio cores |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for c in workloads:
        for n in meta["workers"]:
            metrics = [median(r[i] for r in groups[c.name, n, e]) for i in range(3) for e in ENGINES]
            chart.append((c, n, *metrics[:2]))
            cells = " | ".join(f"{m:,.2f}" for m in metrics)
            lines.append(f"| {NAMES[c.name]} | {n} | {cells} |")
    charts.costs(directory / "cpu.svg", "CPU cost per operation", "Nanoseconds per operation", chart)
    return lines


def affinity_table(directory, meta, cases):
    path = directory / "affinity.csv"
    if not path.exists():
        if meta.get("affinity_enabled"):
            raise ValueError("Missing CPU affinity samples")
        return []
    case = next(c for c in cases if c.name == "read64k")
    groups = defaultdict(list)
    with path.open(newline="") as stream:
        for row, (trial, cpus, engine) in zip(csv.DictReader(stream), affinity_plan(meta, case), strict=True):
            observed = (int(row["round"]), list(map(int, row["cpus"].split())), row["engine"])
            if observed != (trial, cpus, engine):
                raise ValueError("Unexpected affinity trial order or group")
            ns = int(row["elapsed_ns"])
            rate = float(row["mib_s"])
            if ns <= 0 or not math.isclose(rate, case.iters * case.size / MIB * 1e9 / ns):
                raise ValueError("Invalid affinity trial throughput")
            groups[len(cpus), engine].append((rate, int(row["voluntary"])))
    lines = ["", "## CPU affinity", "",
             f"A single task reads 64 KiB blocks with four workers. Each CPU set width gets {meta['rounds']} rounds "
             "with rotating CPU IDs. Rates are median MiB/s [Q1, Q3]. Switches are voluntary, per process, "
             "including warmup. [Affinity samples](affinity.csv)", "",
             "| CPUs | nanio | Tokio | Tokio ring | nanio switches | Tokio switches | Ring switches |",
             "|---:|---:|---:|---:|---:|---:|---:|"]
    for width in range(1, len(meta["server_cpus"]) + 1):
        rates, switches = [], []
        for engine in case.engines:
            values = groups[width, engine]
            low, mid, high = quartiles([r for r, _ in values])
            rates.append(f"{mid:,.0f} [{low:,.0f}, {high:,.0f}]")
            switches.append(f"{median(s for _, s in values):,.0f}")
        lines.append(f"| {width} | " + " | ".join(rates + switches) + " |")
    return lines


def throughput_table(directory, cases, workers, table):
    groups = [(title, [c for c in cases if c.kind in kinds]) for title, kinds in GROUPS.items()]
    groups = [(title, tasks) for title, tasks in groups if tasks]
    if not groups:
        return []
    charts.throughput(directory / "throughput.svg", groups, workers, table)
    lines = ["", "## Throughput", "",
             "Higher is better. Absolute rates are medians. Each ratio is the median of nanio ÷ standard Tokio "
             "within the same round, followed by its first and third quartiles. M means million. "
             "TCP counts complete round trips or request bytes only.", "",
             "![Throughput ratios and interquartile ranges](throughput.svg)", "",
             "| Workload | Workers | Unit | nanio | Tokio | Ratio [Q1, Q3] |",
             "|---|---:|---|---:|---:|---:|"]
    for _, tasks in groups:
        for c in tasks:
            for n in workers:
                row = table[c.name, n, "nanio"]
                cells = " | ".join(number(table[c.name, n, e]["median"]) for e in ENGINES)
                ratio = f"{row['ratio_median']:.3f} [{row['ratio_q1']:.3f}, {row['ratio_q3']:.3f}]"
                lines.append(f"| {NAMES[c.name]} | {n} | {c.unit} | {cells} | {ratio} |")
    reads = [c for c in cases if c.kind == "read"]
    if reads:
        lines += ["", "### Warm page cache", "",
                  "Median MiB/s. The third build enables the experimental io_uring backend in the same Tokio "
                  "release. A separate syscall trace checks all three read paths before timing.", "",
                  "| Workload | Workers | nanio | Standard Tokio | Tokio ring |", "|---|---:|---:|---:|---:|"]
        for c in reads:
            for n in workers:
                cells = " | ".join(number(table[c.name, n, e]["median"]) for e in c.engines)
                lines.append(f"| {NAMES[c.name]} | {n} | {cells} |")
    return lines


def latency_table(directory, cases, workers, table):
    tasks = [c for c in cases if c.kind in ("timer", "tcp")]
    if not tasks:
        return []
    lines = ["", "## Latency", "",
             "Microseconds, lower is better. Each cell shows the median of per-round nearest-rank percentiles. "
             "Sleep durations include the requested millisecond. TCP times cover one loopback round trip.", "",
             "![P99 latency in microseconds](latency.svg)", "",
             "| Workload | Workers | nanio P50 | Tokio P50 | nanio P95 | Tokio P95 | nanio P99 | Tokio P99 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    chart = []
    total = early = 0
    for c in tasks:
        for n in workers:
            pair = [table[c.name, n, e] for e in ENGINES]
            times = [r[k] / 1000 for k in ("p50_ns", "p95_ns", "p99_ns") for r in pair]
            chart.append((c, n, *times[-2:]))
            cells = " | ".join(f"{t:,.2f}" for t in times)
            lines.append(f"| {NAMES[c.name]} | {n} | {cells} |")
            if c.kind == "timer":
                total += sum(c.iters * c.lanes * r["rounds"] for r in pair)
                early += sum(r["early_total"] for r in pair)
    if total:
        lines += ["", f"Across both runtimes, {early:,} of {total:,} measured sleeps returned early."]
    charts.costs(directory / "latency.svg", "P99 latency", "Microseconds", chart)
    return lines


def memory_table(directory, cases, workers, table):
    tasks = [c for c in cases if c.kind == "parked"]
    if not tasks:
        return []
    lines = ["", "## Memory", "",
             "Tasks wait on a semaphore with zero permits. The main thread holds every handle. The median RSS "
             "increase per task includes waiters, handles, allocator overhead and any space reserved for the eventual "
             "output. No output has been returned at sampling time.", "",
             "![Incremental resident bytes per task](memory.svg)", "",
             "| Workload | Tasks | Workers | Runtime | Threads | Idle MiB | Parked MiB | B/task |",
             "|---|---:|---:|---|---:|---:|---:|---:|"]
    chart = []
    for c in tasks:
        for n in workers:
            chart.append((c, n, *(table[c.name, n, e]["median"] for e in ENGINES)))
            for e, name in zip(ENGINES, ("nanio", "Tokio")):
                row = table[c.name, n, e]
                lines.append(f"| {NAMES[c.name]} | {c.lanes:,} | {n} | {name} | {row['parked_threads']:g} | "
                             f"{row['idle_kib']/1024:.2f} | {row['parked_kib']/1024:.2f} | {row['median']:.2f} |")
    charts.costs(directory / "memory.svg", "Incremental resident memory", "Bytes per parked task", chart)
    return lines


def report(directory, meta, cases, table):
    workers = meta["workers"]
    revision = meta["revision"][:12] or "unavailable"
    source = f"Working tree based on `{revision}`" if meta["runtime_modified"] else f"Revision `{revision}`"
    lines = ["# nanio vs Tokio", "",
             f"Workloads {len(cases)} · Workers {', '.join(map(str, workers))} · Rounds per group {meta['rounds']} · "
             f"{len(table) * meta['rounds']:,} main process samples", "",
             "[Raw trials](rounds.csv) · [Summary](summary.csv) · [Environment and source hashes](environment.json)", "",
             f"- {meta['cpu']} · Linux {meta['kernel']} · {meta['fs']} · {meta['governor']} governor",
             f"- Tokio {meta['tokio']} · {meta['rustc']} · {source}",
             f"- Runtime CPUs `{meta['server_cpus']}` · TCP client CPUs `{meta['client_cpus']}`",
             f"- Measurement started {meta['started']} · source SHA-256 `{meta['source_sha256']}`", "",
             "These measurements describe one host. File reads use a warm page cache and TCP runs over loopback. "
             "Worker counts exclude the calling thread and any auxiliary threads."]
    lines += throughput_table(directory, cases, workers, table)
    lines += latency_table(directory, cases, workers, table)
    lines += memory_table(directory, cases, workers, table)
    lines += cost_table(directory, meta, cases)
    lines += affinity_table(directory, meta, cases)
    with (directory / "summary.csv").open("w", newline="") as out:
        writer = csv.DictWriter(out, next(iter(table.values())).keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(table.values())
    (directory / "report.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path, nargs="?", default=OUT / "results")
    target = parser.parse_args().directory
    info, workloads, results = load(target)
    report(target, info, workloads, summary(info, workloads, results))
    print(f"Generated {target / 'report.md'}")

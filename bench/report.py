import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import median, quantiles

from run import MIB, OUT, Case, affinity_plan, checksum, schedule

NAMES = {
    "spawn": "创建并等待任务",
    "chain": "逐个创建并等待子任务",
    "chain_long": "逐个创建并等待，长样本",
    "yield": "主动让出",
    "mutex": "共享互斥锁",
    "mpsc": "有界 MPSC",
    "mpsc_work": "MPSC，计算 256 轮",
    "mpsc_heavy": "MPSC，计算 4096 轮",
    "rwlock": "读写锁，七读一写",
    "semaphore": "多许可信号量",
    "oneshot": "单次通道创建与收发",
    "select": "选择并取消长定时器",
    "join": "组合等待并主动让出",
    "timeout": "带超时的主动让出",
    "read128k_x16": "128 KiB 并发读 × 16",
    "tcp4k_x32": "4 KiB TCP × 32",
    "pingpong": "双向通道往返",
    "read4k": "4 KiB 顺序读",
    "read64k": "64 KiB 顺序读",
    "read64k_x8": "64 KiB 并发读 × 8",
    "write64k": "64 KiB 写入并同步",
    "sleep1": "1 ms 单任务",
    "sleep64": "1 ms 并发 × 64",
    "tcp64": "64 B TCP × 1",
    "tcp64_x16": "64 B TCP × 16",
    "tcp64k_x8": "64 KiB TCP × 8",
    "parked": "挂起任务",
    "parked4k": "挂起任务，4 KiB 输出",
}


def quartiles(values):
    if len(values) == 1:
        return values * 3
    return quantiles(values, n=4, method="inclusive")


def load(directory):
    meta = json.loads((directory / "environment.json").read_text())
    if "finished" not in meta:
        raise ValueError("测试还未完整结束")
    if "extras_finished" in meta and not meta["extras_finished"]:
        raise ValueError("追加的 CPU 或亲和性测试尚未结束")
    cases = [Case(**c) for c in meta["cases"]]
    data = defaultdict(list)
    with (directory / "rounds.csv").open(newline="") as stream:
        rows = iter(csv.DictReader(stream))
        for trial, case, n, order in schedule(cases, meta["workers"], meta["rounds"], meta["seed"]):
            checks = set()
            for position, engine in enumerate(order, 1):
                row = next(rows, None)
                if row is None:
                    raise ValueError("原始数据不完整")
                values = (int(row["round"]), row["name"], int(row["workers"]), row["engine"], int(row["position"]))
                if values != (trial, case.name, n, engine, position):
                    raise ValueError(f"样本顺序或分组错误，{values}")
                config = tuple(int(row[k]) for k in ("lanes", "iterations", "warmup", "bytes"))
                if config != (case.lanes, case.iters, case.warmup, case.size) or row["unit"] != case.unit:
                    raise ValueError(f"工作量不匹配，{values}")
                checks.add((row["check"], row["warm_check"]))
                if case.kind == "parked":
                    value = (int(row["parked_kib"]) - int(row["idle_kib"])) * 1024 / case.lanes
                else:
                    if case.kind != "read" and any(int(row[key]) != checksum(case, count, b"") for key, count in
                                                    (("check", case.iters), ("warm_check", case.warmup))):
                        raise ValueError(f"操作校验和不符，{values}")
                    count = case.lanes * case.iters
                    elapsed = int(row["elapsed_ns"])
                    if elapsed <= 0:
                        raise ValueError(f"计时无效，{values}")
                    value = count * 1e9 / elapsed
                    if case.unit == "MiB/s":
                        value *= case.size / MIB
                    if case.kind in ("timer", "tcp"):
                        percentiles = [int(row[k]) for k in ("p50_ns", "p95_ns", "p99_ns", "max_ns")]
                        if int(row["latencies"]) != count or min(percentiles) < 0 or sorted(percentiles) != percentiles:
                            raise ValueError(f"延迟分位数无效，{values}")
                    if case.kind == "timer":
                        if not 0 <= int(row["early"]) <= count:
                            raise ValueError(f"提前返回计数无效，{values}")
                        value = int(row["p50_ns"]) / 1000
                if not math.isclose(float(row["value"]), value) or value <= 0:
                    raise ValueError(f"计量值不匹配，{values}")
                data[case.name, n, engine].append(row)
            if len(checks) != 1:
                raise ValueError(f"不同实现的校验和不符，{case.name}")
        if next(rows, None):
            raise ValueError("多余样本")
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
                if case.before:
                    old = series(case, n, "before", "value")
                    ratios = [a / b for a, b in zip(vals, old, strict=True)]
                    row["change_q1"], row["change_median"], row["change_q3"] = quartiles(ratios)
                table[case.name, n, engine] = row
    return table


def number(value):
    if value >= 1000000:
        return f"{value / 1000000:.3f} M"
    if value >= 10000:
        return f"{value:,.0f}"
    return f"{value:,.1f}"


def chart(path, tasks, workers, table):
    if not tasks:
        return
    height = 160 + len(tasks) * 53
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 980 {height}" role="img">',
           '<title>nanio 与常规 Tokio 的吞吐比，按工作线程数分组</title>',
           '<rect width="100%" height="100%" fill="#f8fafc" rx="14"/>',
           '<g font-family="Inter, Noto Sans CJK SC, sans-serif" fill="#162843">']

    def label(x, y, text, size=14, color="#162843", anchor="start", weight=400):
        svg.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" text-anchor="{anchor}" font-weight="{weight}">{text}</text>')

    ratios = [table[case.name, n, "nanio"][q] for case in tasks for n in workers for q in ("ratio_q1", "ratio_q3")]
    low = min(-1, math.floor(math.log2(min(ratios))))
    high = max(1, math.ceil(math.log2(max(ratios))))

    def pos(ratio):
        return round(230 + (math.log2(ratio) - low) * 580 / (high - low), 2)

    label(26, 36, "nanio / Tokio   吞吐量", 23, weight=700)
    label(26, 63, "每轮配对比值的中位数与四分位区间，横轴为对数刻度。", 14, "#43536b")
    colors = ("#087873", "#b74d1f")
    for i, n in enumerate(workers):
        label(837 + i * 78, 63, f"{n} 线程", 14, colors[i], "middle", 700)
    bottom = height - 44
    for exponent in range(low, high + 1):
        factor = 2 ** exponent
        x = pos(factor)
        stroke = "#43536b" if factor == 1 else "#d5dde6"
        svg.append(f'<path d="M{x} 100 V{bottom}" stroke="{stroke}" stroke-width="{2 if factor == 1 else 1}"/>')
        label(x, 91, f"{factor:g}×", 13, stroke if factor == 1 else "#52647b", "middle")
    for line, case in enumerate(tasks):
        center = 125 + line * 53
        label(26, center + 5, NAMES[case.name], 15, weight=500)
        for i, n in enumerate(workers):
            row = table[case.name, n, "nanio"]
            y = center + 7 * (2 * i - len(workers) + 1)
            x1, x2 = pos(row["ratio_q1"]), pos(row["ratio_q3"])
            x = pos(row["ratio_median"])
            svg += [f'<path d="M{x1} {y} H{x2}" stroke="{colors[i]}" stroke-width="4" stroke-linecap="round"/>',
                    f'<circle cx="{x}" cy="{y}" r="5" fill="{colors[i]}"/>']
            label(837 + i * 78, center + 5, f"{row['ratio_median']:.2f}×", 15, colors[i], "middle", 600)
        svg.append(f'<path d="M26 {center + 26} H954" stroke="#d5dde6"/>')
    label(230, bottom + 24, "← Tokio 更快", 13, "#52647b")
    label(810, bottom + 24, "nanio 更快 →", 13, "#52647b", "end")
    path.write_text("\n".join(svg + ["</g></svg>"]) + "\n")


def cost_table(directory, meta, cases):
    path = directory / "cpu.csv"
    if not path.exists():
        if meta.get("cpu_rounds"):
            raise ValueError("缺少 CPU 样本")
        return []
    with path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    workloads = [c for c in cases if c.name in meta.get("cpu_cases", ("spawn", "yield", "mutex", "mpsc"))]
    groups = defaultdict(list)
    rounds = meta.get("cpu_rounds") or max(int(row["round"]) for row in rows)
    expected = ((trial, c, n, e)
                for trial, c, n, engines in schedule(workloads, meta["workers"], rounds, meta["seed"])
                for e in engines)
    for row, (trial, c, n, engine) in zip(rows, expected, strict=True):
        if (int(row["round"]), row["name"], int(row["workers"]), row["engine"]) != (trial, c.name, n, engine):
            raise ValueError("CPU 样本分组或顺序错误")
        ops = c.lanes * (c.iters + c.warmup)
        user, system = float(row["user_s"]), float(row["system_s"])
        cpu = user + system
        if (not math.isfinite(cpu) or min(user, system) < 0 or int(row["ops"]) != ops
                or not math.isclose(cpu * 1e9 / ops, float(row["cpu_ns_per_op"]))):
            raise ValueError("CPU 样本的工作量或时间不符")
        wall = float(row["wall_s"])
        if not math.isfinite(wall) or wall <= 0 or not math.isclose(cpu / wall, float(row["cpu_cores"])):
            raise ValueError("CPU 核心使用量与耗时不符")
        if min(int(row["voluntary"]), int(row["involuntary"])) < 0:
            raise ValueError("CPU 上下文切换次数无效")
        groups[c.name, n, engine].append((cpu * 1e9 / ops, int(row["voluntary"]) * 1000 / ops, cpu / wall))
    names = {"before": "原版", "nanio": "nanio", "tokio": "Tokio"}
    engines = ["before", "nanio", "tokio"] if meta.get("before_revision") else ["nanio", "tokio"]
    headers = [f"{names[e]} {title}" for title in ("CPU ns/次", "主动切换/千次") for e in engines]
    lines = ["", "## 独立 CPU 测量", "",
             f"另测 {rounds} 轮。Linux 子进程资源统计覆盖创建、预热、正式运行和退出。CPU 时间为进程各线程用户态和内核态时间之和，分母包括预热操作。主动上下文切换按每千次操作计算。详见 [CPU 原始记录](cpu.csv)。", "",
             "| 负载 | 工作线程 | " + " | ".join(headers) + " |",
             "|---|---:|" + "---:|" * len(headers)]
    for c in workloads:
        for n in meta["workers"]:
            cells = []
            for idx in (0, 1):
                for engine in engines:
                    metric = median(r[idx] for r in groups[c.name, n, engine])
                    cells.append(f"{metric:,.2f}")
            lines.append(f"| {NAMES[c.name]} | {n} | " + " | ".join(cells) + " |")
    if meta.get("report_core_usage"):
        lines += ["", "### 平均 CPU 核心使用量", "",
                  "按进程累计 CPU 时间除以实际经过时间计算，表中为各轮中位数，包含主线程、预热与启动退出开销。", "",
                  "| 负载 | 工作线程 | " + " | ".join(names[e] for e in engines) + " |",
                  "|---|---:|" + "---:|" * len(engines)]
        for c in workloads:
            for n in meta["workers"]:
                cells = [f"{median(r[2] for r in groups[c.name, n, e]):.2f}" for e in engines]
                lines.append(f"| {NAMES[c.name]} | {n} | " + " | ".join(cells) + " |")
    return lines


def affinity_table(directory, meta, cases):
    path = directory / "affinity.csv"
    if not path.exists():
        if meta.get("affinity_enabled"):
            raise ValueError("缺少 CPU 亲和性对照样本")
        return []
    case = next(c for c in cases if c.name == "read64k")
    groups = defaultdict(list)
    with path.open(newline="") as stream:
        for row, (trial, cpus, engine) in zip(csv.DictReader(stream), affinity_plan(meta, case), strict=True):
            observed = (int(row["round"]), list(map(int, row["cpus"].split())), row["engine"])
            if observed != (trial, cpus, engine):
                raise ValueError("CPU 亲和性对照的分组或顺序错误")
            ns = int(row["elapsed_ns"])
            rate = float(row["mib_s"])
            if ns <= 0 or not math.isclose(rate, case.iters * case.size / MIB * 1e9 / ns):
                raise ValueError("CPU 亲和性对照的吞吐率不符")
            groups[len(cpus), engine].append((rate, int(row["voluntary"])))
    before = " 原版 |" if case.before else ""
    lines = ["", "## 64 KiB 顺序读与 CPU 亲和性", "",
             f"固定 4 个工作线程和 1 个读取任务。只改变进程允许使用的 CPU 集合，轮换 CPU 编号，每组另测 {meta['rounds']} 轮。吞吐为 MiB/s，方括号内为四分位区间。主动切换为进程全生命周期的次数，包含预热。详见 [亲和性对照数据](affinity.csv)。", "",
             f"| 可用 CPU 数 |{before} nanio [Q1, Q3] | 常规 Tokio | Tokio 实验性 io_uring | nanio 主动切换次数 |",
             "|" + "---:|" * (5 + int(case.before))]
    for width in range(1, len(meta["server_cpus"]) + 1):
        group = groups[width, "nanio"]
        q1, mid, q3 = quartiles([r[0] for r in group])
        switches = median(r[1] for r in group)
        other = [median(r[0] for r in groups[width, e]) for e in ("tokio", "tokio-ring")]
        old = f" {median(r[0] for r in groups[width, 'before']):,.1f} |" if case.before else ""
        lines.append(f"| {width} |{old} {mid:,.1f} [{q1:,.1f}, {q3:,.1f}] | {other[0]:,.1f} | {other[1]:,.1f} | {switches:,.1f} |")
    return lines


def comparison_note(meta, reads):
    current = "当前工作区"
    if meta.get("revision") and meta.get("runtime_modified") is False:
        current = f"提交 `{meta['revision'][:12]}`"
    entry = meta.get("before_entry", "main.rt")
    if entry == "legacy.rt":
        source = f"{current}使用 `main.rt`，原版使用 `legacy.rt`。两者共用 `workload.rt` 和 `mixed.rt`。"
    elif entry == "main.rt":
        source = f"{current}和原版使用相同的 Rattle 测试入口。"
    else:
        raise ValueError(f"未知的对照版本入口 {entry}")
    extra = "，读取测试另加入 Tokio 实验性 io_uring 构建" if reads else ""
    return f"原版为 nanio 的 Git 提交 `{meta['before_revision'][:12]}`。{source}三种实现逐轮交错{extra}。"


def report(directory, meta, cases, table):
    rows = list(table.values())
    with (directory / "summary.csv").open("w", newline="") as out:
        writer = csv.DictWriter(out, rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    workers = meta["workers"]
    tasks = [c for c in cases if c.kind not in ("timer", "parked")]
    timers = [c for c in cases if c.kind == "timer"]
    channels = [c for c in cases if c.kind == "tcp"]
    reads = [c for c in cases if c.kind == "read"]
    lines = ["# nanio 与 Tokio 实测", "",
             f"{meta['cpu']}，Linux {meta['kernel']}，{meta['fs']}。Tokio {meta['tokio']}，{meta['rustc']}。",
             f"每组 {meta['rounds']} 轮，共 {len(rows) * meta['rounds']:,} 个独立进程样本。运行时使用 CPU {meta['server_cpus']}，独立 TCP 客户端使用 CPU {meta['client_cpus']}。",
             "", "[原始数据](rounds.csv) · [汇总数据](summary.csv) · [环境与工作量](environment.json)"]
    before = meta.get("before_revision")
    columns = {"nanio": "nanio", "tokio": "Tokio"}
    if before:
        columns = {"before": "原版", **columns}
        lines.extend(["", comparison_note(meta, reads)])
    if tasks:
        lines += ["", "## 端到端吞吐量", "",
                  "表中吞吐量为各轮中位数，越高越好。M 表示百万。比值先按轮次计算 nanio ÷ 常规 Tokio，再取中位数及四分位区间。TCP 按每秒完整往返次数或请求方向的 MiB/s 计算。", ""]
        if len(workers) <= 2:
            chart(directory / "throughput.svg", tasks, workers, table)
            lines += ["![吞吐量对比](throughput.svg)", ""]
        if before:
            lines += ["相对原版一列也采用逐轮配对比值。两个比值的分子均为当前 nanio 的吞吐量。", "",
                      "| 负载 | 工作线程 | 单位 | 原版 | nanio | Tokio | 相对原版 [Q1, Q3] | 相对 Tokio [Q1, Q3] |", "|---|---:|---|---:|---:|---:|---:|---:|"]
        else:
            lines += ["| 负载 | 工作线程 | 单位 | nanio | Tokio | 比值 [Q1, Q3] |", "|---|---:|---|---:|---:|---:|"]
        for c in tasks:
            for n in workers:
                a = table[c.name, n, "nanio"]
                cells = [number(table[c.name, n, e]["median"]) for e in columns]
                for field in (["change", "ratio"] if before else ["ratio"]):
                    cells.append(f"{a[field + '_median']:.3f} [{a[field + '_q1']:.3f}, {a[field + '_q3']:.3f}]")
                lines.append(f"| {NAMES[c.name]} | {n} | {c.unit} | " + " | ".join(cells) + " |")
    if reads:
        lines += ["", "## 热缓存文件读取", "", "额外一列使用同一 Tokio 版本的实验性 io_uring 驱动。单位为 MiB/s。", "",
                  "| 负载 | 工作线程 | nanio | 常规 Tokio | Tokio 实验性 io_uring |", "|---|---:|---:|---:|---:|"]
        for c in reads:
            for n in workers:
                cells = " | ".join(number(table[c.name, n, e]["median"]) for e in ("nanio", "tokio", "tokio-ring"))
                lines.append(f"| {NAMES[c.name]} | {n} | {cells} |")
    if timers or channels:
        title = "和".join(s for s, group in [("定时器", timers), ("回环 TCP", channels)] if group)
        detail = "定时器从发起 1 ms 睡眠开始计时，包含等待时间。" if timers else ""
        headers = [f"{label} {p}" for p in ("P50", "P99") for label in columns.values()]
        lines += ["", f"## {title} 延迟", "",
                  "单位为微秒。各轮内按最近秩计算分位数，表中为各轮分位数的中位数。" + detail, "",
                  "| 负载 | 工作线程 | " + " | ".join(headers) + " |", "|---|---:|" + "---:|" * len(headers)]
        for c in timers + channels:
            for n in workers:
                cells = " | ".join(f"{table[c.name, n, e][key]/1000:,.2f}" for key in ("p50_ns", "p99_ns") for e in columns)
                lines.append(f"| {NAMES[c.name]} | {n} | {cells} |")
    if timers:
        total = sum(c.iters * c.lanes for c in timers) * len(workers) * meta["rounds"] * len(columns)
        early = sum(r["early_total"] for r in rows if r["early_total"] != "")
        lines += ["", f"累计测量 {total:,} 次 1 ms 睡眠，观察到 {early:,} 次提前返回。"]
    memory = [c for c in cases if c.kind == "parked"]
    if memory:
        lines += ["", "## 挂起任务的进程常驻内存", "",
                  "任务等待零许可的信号量，主线程保留所有句柄。每任务增量按同一进程两次 RSS 的差值除以任务数计算，包含任务、等待队列、句柄和分配器开销。"]
    for parked in memory:
        if parked.size == 4096:
            lines += ["", "下表的任务返回 4 KiB 定长数组。采样时任务尚未返回，测量包括运行时预留的输出空间。"]
        lines += ["", f"| 运行时 | 工作线程 | 进程线程 | 空闲 MiB | 挂起 {parked.lanes:,} 个任务后 MiB | 增量 B/任务 |", "|---|---:|---:|---:|---:|---:|"]
        for n in workers:
            for e in columns:
                a = table[parked.name, n, e]
                label = columns[e] if before else e
                lines.append(f"| {label} | {n} | {a['parked_threads']:g} | {a['idle_kib']/1024:.2f} | {a['parked_kib']/1024:.2f} | {a['median']:.1f} |")
    lines.extend(cost_table(directory, meta, cases))
    lines.extend(affinity_table(directory, meta, cases))
    (directory / "report.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path, nargs="?", default=OUT / "results")
    target = parser.parse_args().directory
    info, workloads, results = load(target)
    report(target, info, workloads, summary(info, workloads, results))
    print(f"已生成报告 {target / 'report.md'}")

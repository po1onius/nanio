import argparse
import csv
import hashlib
import json
import resource
import tempfile
import time
from pathlib import Path

from run import BINS, OUT, Case, affinity_plan, measure, prepare, schedule, stamp


def timed_process(engine, case, workers, cwd, server, client):
    start = resource.getrusage(resource.RUSAGE_CHILDREN)
    when = time.perf_counter()
    result = measure(engine, case, workers, cwd, None, server, client)
    wall = time.perf_counter() - when
    end = resource.getrusage(resource.RUSAGE_CHILDREN)
    ops = case.lanes * (case.iters + case.warmup)
    user = end.ru_utime - start.ru_utime
    system = end.ru_stime - start.ru_stime
    return result, dict(ops=ops, wall_s=wall, user_s=user, system_s=system,
                        voluntary=end.ru_nvcsw - start.ru_nvcsw,
                        involuntary=end.ru_nivcsw - start.ru_nivcsw,
                        cpu_ns_per_op=(user + system) * 1e9 / ops,
                        cpu_cores=(user + system) / wall)


def affinity(directory, meta, case):
    fields = ["round", "cpus", "engine", "elapsed_ns", "mib_s", "user_s", "system_s", "voluntary", "involuntary"]
    with tempfile.TemporaryDirectory(dir=OUT) as tmp, (directory / "affinity.csv").open("w", newline="") as out:
        cwd = Path(tmp)
        prepare(cwd, [case], meta["seed"])
        writer = csv.DictWriter(out, fields, lineterminator="\n")
        writer.writeheader()
        for trial, cpus, engine in affinity_plan(meta, case):
            result, usage = timed_process(engine, case, 4, cwd, cpus, meta["client_cpus"])
            writer.writerow(dict(round=trial, cpus=" ".join(map(str, cpus)), engine=engine,
                                 elapsed_ns=result["elapsed_ns"], mib_s=result["value"],
                                 user_s=usage["user_s"], system_s=usage["system_s"],
                                 voluntary=usage["voluntary"], involuntary=usage["involuntary"]))
            if engine == "nanio":
                print(f"Read affinity round {trial}, workers=4, CPUs={cpus}", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path, nargs="?", default=OUT / "results")
    parser.add_argument("--rounds", type=int, default=6)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("Round count must be positive")
    record = args.directory / "environment.json"
    meta = json.loads(record.read_text())
    if "finished" not in meta:
        raise ValueError("Finish the main run before measuring CPU costs")
    for engine in BINS:
        digest = hashlib.sha256(BINS[engine].read_bytes()).hexdigest()
        if digest != meta["binaries"][engine]["sha256"]:
            raise ValueError(f"{engine} binary differs from the main run")
    cases = [Case(**c) for c in meta["cases"] if c["name"] in meta["cpu_cases"]]
    read = next((Case(**c) for c in meta["cases"] if c["name"] == "read64k"), None)
    affinity_enabled = read is not None and 4 in meta["workers"] and len(meta["server_cpus"]) > 1
    meta.update(cpu_rounds=args.rounds if cases else 0, affinity_enabled=affinity_enabled, extras_finished=None)
    record.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    if affinity_enabled:
        affinity(args.directory, meta, read)
    if cases:
        cpu_costs(args.directory, meta, cases, args.rounds)
    meta.update(extras_finished=stamp())
    record.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")


def cpu_costs(directory, meta, cases, rounds):
    fields = ["round", "name", "workers", "engine", "ops", "wall_s", "user_s", "system_s",
              "voluntary", "involuntary", "cpu_ns_per_op", "cpu_cores"]
    with tempfile.TemporaryDirectory(dir=OUT) as tmp, (directory / "cpu.csv").open("w", newline="") as out:
        writer = csv.DictWriter(out, fields, lineterminator="\n")
        writer.writeheader()
        for trial, case, n, engines in schedule(cases, meta["workers"], rounds, meta["seed"]):
            for engine in engines:
                _, usage = timed_process(engine, case, n, Path(tmp), meta["server_cpus"], meta["client_cpus"])
                writer.writerow(dict(round=trial, name=case.name, workers=n, engine=engine, **usage))
            print(f"CPU round {trial}, workers={n}, workload={case.name}", flush=True)


if __name__ == "__main__":
    main()

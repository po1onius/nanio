import csv
import hashlib
import itertools
import json
import shutil
import tempfile
import unittest
from collections import Counter, defaultdict
from pathlib import Path
from unittest.mock import patch

import report
import run


SNAPSHOT = Path(__file__).resolve().parent / "results"
OPTIMIZED = SNAPSHOT.with_name("optimized")


class Measurements(unittest.TestCase):
    def test_build_records_are_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            artifacts = ("program", "verdict")
            with self.assertRaisesRegex(RuntimeError, "缺少构建记录"):
                run.check_build(path, artifacts)
            entries = []
            for name in artifacts:
                data = name.encode()
                (path / name).write_bytes(data)
                entries.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
            (path / "binaries.sha256").write_text("".join(entries))
            run.check_build(path, artifacts)
            (path / "verdict").write_bytes(b"")
            with self.assertRaisesRegex(RuntimeError, "构建产物"):
                run.check_build(path, artifacts)

    def test_parked_output_sizes(self):
        parked = [c for c in run.CASES if c.kind == "parked"]
        self.assertEqual([run.arguments(c, 1)["BYTES"] for c in parked], ["1", "4096"])
        self.assertTrue(all(c.unit == "B/task" for c in parked))

    def test_four_way_interleaving(self):
        case = run.Case("comparison", "read", 1, 4, 2, 4096, before=True)
        trials = [engines for _, _, _, engines in run.schedule([case], [4], 24, 5)]
        self.assertEqual(Counter(trials), Counter(itertools.permutations(("before", "nanio", "tokio", "tokio-ring"))))

    def test_order_balances_each_worker_count_and_case(self):
        cases = [run.CASES[0], next(c for c in run.CASES if c.kind == "read")]
        order = list(run.schedule(cases, [1, 4], 12, 15))
        self.assertEqual(order, list(run.schedule(cases, [1, 4], 12, 15)))
        groups = defaultdict(Counter)
        for _, case, n, engines in order:
            groups[case, n][engines] += 1
        for case, n in itertools.product(cases, [1, 4]):
            permutations = list(itertools.permutations(case.engines))
            self.assertEqual(groups[case, n], Counter(permutations * (12 // len(permutations))))

    def test_cpu_affinity(self):
        with patch("os.sched_getaffinity", return_value=set(range(8))):
            self.assertEqual(run.cpu_groups("1-3,5", "6,7"), ([1, 2, 3, 5], [6, 7]))
            for groups in [("1-3", "3-6"), ("1", "8"), (None, "0")]:
                with self.assertRaises(ValueError):
                    run.cpu_groups(*groups)

    def test_affinity_rotation(self):
        case = next(c for c in run.CASES if c.name == "read64k")
        meta = dict(server_cpus=[2, 3, 4, 5, 6, 7], seed=5, rounds=18)
        uses = defaultdict(Counter)
        for _, cpus, engine in run.affinity_plan(meta, case):
            uses[engine, len(cpus)].update(cpus)
        for engine, width in itertools.product(case.engines, range(1, 7)):
            self.assertEqual(uses[engine, width], Counter({cpu: 3 * width for cpu in meta["server_cpus"]}))

    def test_checksums(self):
        for kind, expected in [("spawn", 12), ("chain", 21), ("mpsc", 21), ("pingpong", 21), ("mutex", 6), ("write", 24), ("read", 102)]:
            case = run.Case(kind, kind, 3, 2, 1, 4)
            self.assertEqual(run.checksum(case, 2, bytes([1, 2, 3, 4, 5, 6, 7, 24])), expected)

    def test_nearest_rank_and_early_wake(self):
        case = run.Case("sleep", "timer", 2, 2, 1)
        row = run.parse("4000000 4 2\n2000000\n900000\n1001000\n1000000\n", case, (4, 2))
        self.assertEqual((row["p50_ns"], row["p95_ns"], row["p99_ns"]), (1000000, 2000000, 2000000))
        self.assertEqual((row["early"], row["value"], row["unit"]), (1, 1000, "us/sleep"))

    def test_round_trip_counts_only_request_bytes(self):
        for size, expected, unit in [(64, 8, "req/s"), (65536, 0.5, "MiB/s")]:
            case = run.Case("echo", "tcp", 2, 2, 1, size)
            row = run.parse("500000000 4 2 125000000\n10\n20\n30\n40\n", case, (4, 2))
            self.assertEqual((row["value"], row["unit"], row["client_cpu_ns"]), (expected, unit, 125000000))

    def test_reject_invalid_trials(self):
        case = run.Case("sleep", "timer", 1, 1, 1)
        for text in ["0 1 1\n4", "1 1 0\n4", "1 0 1\n4", "1 1 1", "1 1 1\n4\n4", "1 1 1 9\n4", "1 1 1\n-1"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                run.parse(text, case, (1, 1))

    def test_paired_ratio_and_single_round(self):
        self.assertEqual(report.quartiles([2]), [2, 2, 2])
        case = run.CASES[0]
        data = defaultdict(list)
        for engine, values in [("nanio", [5, 100, 3]), ("tokio", [1, 10, 3])]:
            for value in values:
                row = dict.fromkeys(run.FIELDS, "")
                row["value"] = str(value)
                data[case.name, 1, engine].append(row)
        stats = report.summary({"workers": [1]}, [case], data)
        self.assertEqual(stats[case.name, 1, "nanio"]["ratio_median"], 5)

    def test_independent_paired_baselines(self):
        case = run.Case("comparison", "spawn", 1, 2, 1, before=True)
        data = defaultdict(list)
        for engine, values in [("nanio", [8, 12, 30]), ("tokio", [2, 12, 10]), ("before", [1, 2, 10])]:
            for value in values:
                data[case.name, 4, engine].append({**dict.fromkeys(run.FIELDS, ""), "value": str(value)})
        stats = report.summary({"workers": [4]}, [case], data)
        self.assertEqual(stats[case.name, 4, "nanio"]["ratio_median"], 3)
        self.assertEqual(stats[case.name, 4, "nanio"]["change_median"], 6)


class RecordedResults(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        for filename in ("rounds.csv", "environment.json", "cpu.csv", "affinity.csv"):
            shutil.copy(SNAPSHOT / filename, self.path)

    def test_regenerate_from_original_trials(self):
        meta, cases, data = report.load(self.path)
        stats = report.summary(meta, cases, data)
        report.report(self.path, meta, cases, stats)
        for filename in ("report.md", "summary.csv", "throughput.svg"):
            self.assertEqual((self.path / filename).read_bytes(), (SNAPSHOT / filename).read_bytes(), filename)

    def test_truncated_trials(self):
        path = self.path / "rounds.csv"
        path.write_text("\n".join(path.read_text().splitlines()[:-1]) + "\n")
        with self.assertRaisesRegex(ValueError, "不完整"):
            report.load(self.path)

    def test_altered_trial(self):
        path = self.path / "rounds.csv"
        with path.open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        for field in ("value", "check", "warm_check", "iterations", "position"):
            with self.subTest(field=field), path.open("w", newline="") as out:
                writer = csv.DictWriter(out, run.FIELDS)
                writer.writeheader()
                writer.writerow({**rows[0], field: "-1"})
                writer.writerows(rows[1:])
            with self.assertRaises(ValueError):
                report.load(self.path)

    def test_truncated_cpu_measurements(self):
        path = self.path / "cpu.csv"
        path.write_text("\n".join(path.read_text().splitlines()[:-1]) + "\n")
        meta, cases, _ = report.load(self.path)
        with self.assertRaises(ValueError):
            report.cost_table(self.path, meta, cases)

    def test_incomplete_cpu_run(self):
        meta, cases, _ = report.load(self.path)
        path = self.path / "cpu.csv"
        lines = path.read_text().splitlines()
        meta["cpu_rounds"] = int(lines[-1].split(",")[0])
        prefix = f"{meta['cpu_rounds']},"
        path.write_text("".join(line + "\n" for line in lines if not line.startswith(prefix)))
        with self.assertRaises(ValueError):
            report.cost_table(self.path, meta, cases)
        path.unlink()
        with self.assertRaisesRegex(ValueError, "缺少 CPU"):
            report.cost_table(self.path, meta, cases)
        meta["extras_finished"] = None
        (self.path / "environment.json").write_text(json.dumps(meta))
        with self.assertRaisesRegex(ValueError, "尚未结束"):
            report.load(self.path)

    def test_changed_cpu_mask(self):
        path = self.path / "affinity.csv"
        lines = path.read_text().splitlines()
        row = lines[1].split(",")
        row[1] = "999"
        lines[1] = ",".join(row)
        path.write_text("\n".join(lines) + "\n")
        meta, cases, _ = report.load(self.path)
        with self.assertRaisesRegex(ValueError, "亲和性"):
            report.affinity_table(self.path, meta, cases)


class OptimizedResults(unittest.TestCase):
    def test_full_comparison(self):
        meta, cases, data = report.load(OPTIMIZED)
        self.assertEqual(meta["workers"], [1, 4])
        self.assertEqual(meta["rounds"], 24)
        self.assertTrue(meta["before_revision"])
        self.assertTrue(meta["extras_finished"])
        self.assertTrue(all(c.before for c in cases))
        self.assertTrue({"chain", "pingpong", "parked4k"} <= {c.name for c in cases})
        for case in cases:
            for n in meta["workers"]:
                orders = Counter(tuple(sorted(case.engines, key=lambda e: int(data[case.name, n, e][i]["position"])))
                                 for i in range(meta["rounds"]))
                expected = list(itertools.permutations(case.engines))
                self.assertEqual(orders, Counter(expected * (meta["rounds"] // len(expected))))
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for filename in ("cpu.csv", "affinity.csv"):
                shutil.copy(OPTIMIZED / filename, folder)
            report.report(folder, meta, cases, report.summary(meta, cases, data))
            for filename in ("report.md", "summary.csv", "throughput.svg"):
                self.assertEqual((folder / filename).read_bytes(), (OPTIMIZED / filename).read_bytes(), filename)
            (folder / "affinity.csv").unlink()
            with self.assertRaisesRegex(ValueError, "缺少 CPU 亲和性"):
                report.affinity_table(folder, meta, cases)


if __name__ == "__main__":
    unittest.main()

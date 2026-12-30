import csv
import hashlib
import itertools
import json
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from unittest.mock import patch

import report
import run


SNAPSHOT = Path(__file__).resolve().parent / "results"
ARTIFACTS = ("report.md", "summary.csv", "throughput.svg", "latency.svg", "memory.svg", "cpu.svg")


class Measurements(unittest.TestCase):
    def test_workload_digest_includes_all_modules(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "main.rt").write_text("mod mixed;")
            module = folder / "mixed.rt"
            original = run.workload_digest(folder)
            module.write_text("fn work() {}")
            with_module = run.workload_digest(folder)
            self.assertNotEqual(original, with_module)
            module.write_text("fn work() { 1 }")
            self.assertNotEqual(with_module, run.workload_digest(folder))

    def test_source_digest_covers_reviewed_ffi(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("tools/build.sh", "tools/check-ffi.sh", "tools/verify-std.sh", "bench/build.sh", "ffi/assumptions.txt"):
                path = root / name
                path.parent.mkdir(exist_ok=True)
                path.write_text(name)
            with patch.object(run, "ROOT", root):
                original = run.source_digest()
                (root / "ffi" / "assumptions.txt").write_text("declaration changed")
                self.assertNotEqual(run.source_digest(), original)

    def test_extended_cases(self):
        self.assertEqual(len(run.CASES), len({case.name for case in run.CASES}))
        for case in run.CASES:
            self.assertIn(case.name, report.NAMES)
        case = run.Case("mixed", "mpsc_work", 3, 2, 1)
        self.assertEqual(run.checksum(case, 2, b""), 13000951633826496834)
        self.assertNotEqual(run.checksum(case, 2, b""), run.checksum(case, 1, b""))

    def test_build_records_are_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            artifacts = ("program", "verdict")
            with self.assertRaisesRegex(RuntimeError, "Missing build record"):
                run.check_build(path, artifacts)
            entries = []
            for name in artifacts:
                data = name.encode()
                (path / name).write_bytes(data)
                entries.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
            (path / "binaries.sha256").write_text("".join(entries))
            run.check_build(path, artifacts)
            (path / "verdict").write_bytes(b"")
            with self.assertRaisesRegex(RuntimeError, "Build artifacts"):
                run.check_build(path, artifacts)

    def test_parked_output_sizes(self):
        parked = [c for c in run.CASES if c.kind == "parked"]
        self.assertEqual([run.arguments(c, 1)["BYTES"] for c in parked], ["1", "4096"])
        self.assertTrue(all(c.unit == "B/task" for c in parked))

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

    def test_physical_cpu_groups(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(run.core_groups([0, 1], root), [])
            for cpu in range(0, 16, 2):
                topology = root / f"cpu{cpu}/topology"
                topology.mkdir(parents=True)
                (topology / "thread_siblings_list").write_text(f"{cpu}-{cpu + 1}\n")
            self.assertEqual(run.core_groups([0, 1, 2, 4, 5], root), [[0, 1], [2], [4, 5]])
            (root / "cpu2/topology/thread_siblings_list").write_text("1-2")
            self.assertEqual(run.core_groups([0, 1, 2], root), [])
        groups = [[i, i + 1] for i in range(0, 16, 2)]
        with patch("os.sched_getaffinity", return_value=set(range(16))), patch.object(Path, "exists", return_value=False):
            with patch("run.core_groups", side_effect=lambda cpus: groups if cpus else []):
                self.assertEqual(run.cpu_groups(None, None), ([6, 8, 10, 12, 14], [0, 2, 4]))
                self.assertEqual(run.cpu_groups("3-7", "0-2"), ([3, 4, 5, 6, 7], [0, 1, 2]))
            with patch("run.core_groups", return_value=[]):
                self.assertEqual(run.cpu_groups(None, None), ([3, 4, 5, 6, 7], [0, 1, 2]))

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

    def test_reservations_and_notifications(self):
        for name in ("reserve", "notify"):
            case = next(c for c in run.CASES if c.kind == name)
            self.assertIn(name, run.CPU_KINDS)
            count = case.lanes * case.iters
            expected = count if name == "notify" else count * (count + 1) // 2
            self.assertEqual(run.checksum(case, case.iters, b""), expected)

    def test_single_workload_report(self):
        case = next(c for c in run.CASES if c.name == "sleep1")
        meta = json.loads((SNAPSHOT / "environment.json").read_text())
        meta.update(workers=[1], cpu_rounds=0, affinity_enabled=False, rounds=1)
        rows = {(case.name, 1, e): dict(median=1100, rounds=1, early_total=0,
                                        p50_ns=1100000, p95_ns=1200000, p99_ns=1300000)
                for e in case.engines}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            report.report(path, meta, [case], rows)
            markdown = (path / "report.md").read_text()
            self.assertIn("latency.svg", markdown)
            self.assertNotIn("throughput.svg", markdown)
            self.assertNotIn("cpu.csv", markdown)
            self.assertNotIn("affinity.csv", markdown)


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
        for filename in ARTIFACTS:
            self.assertEqual((self.path / filename).read_bytes(), (SNAPSHOT / filename).read_bytes(), filename)

    def test_truncated_trials(self):
        path = self.path / "rounds.csv"
        path.write_text("\n".join(path.read_text().splitlines()[:-1]) + "\n")
        with self.assertRaisesRegex(ValueError, "Incomplete"):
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

    def test_cpu_usage_matches_wall_time(self):
        path = self.path / "cpu.csv"
        meta, cases, _ = report.load(self.path)
        with path.open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        for field, value, error in (("wall_s", "0", "core usage"), ("wall_s", "inf", "core usage"),
                                    ("cpu_cores", "100", "core usage"), ("cpu_cores", "nan", "core usage"),
                                    ("system_s", "-1", "workload or timing"), ("involuntary", "-1", "context switch")):
            with self.subTest(field=field, value=value):
                with path.open("w", newline="") as out:
                    writer = csv.DictWriter(out, list(rows[0]))
                    writer.writeheader()
                    writer.writerow({**rows[0], field: value})
                    writer.writerows(rows[1:])
                with self.assertRaisesRegex(ValueError, error):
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
        with self.assertRaisesRegex(ValueError, "Missing CPU"):
            report.cost_table(self.path, meta, cases)
        meta["extras_finished"] = None
        (self.path / "environment.json").write_text(json.dumps(meta))
        with self.assertRaisesRegex(ValueError, "incomplete"):
            report.load(self.path)

    def test_changed_cpu_mask(self):
        path = self.path / "affinity.csv"
        lines = path.read_text().splitlines()
        row = lines[1].split(",")
        row[1] = "999"
        lines[1] = ",".join(row)
        path.write_text("\n".join(lines) + "\n")
        meta, cases, _ = report.load(self.path)
        with self.assertRaisesRegex(ValueError, "affinity"):
            report.affinity_table(self.path, meta, cases)

    def test_missing_affinity(self):
        meta, cases, _ = report.load(self.path)
        (self.path / "affinity.csv").unlink()
        with self.assertRaisesRegex(ValueError, "Missing CPU affinity"):
            report.affinity_table(self.path, meta, cases)

    def test_measured_matrix(self):
        meta, cases, data = report.load(self.path)
        self.assertEqual(cases, run.CASES)
        self.assertEqual(meta["workers"], [1, 4])
        self.assertTrue(meta["extras_finished"])
        self.assertGreater(meta["cpu_rounds"], 0)
        self.assertEqual(meta["cpu_cases"], [c.name for c in cases if c.kind in run.CPU_KINDS])
        for case in cases:
            for n in meta["workers"]:
                orders = Counter(tuple(sorted(case.engines, key=lambda e: int(data[case.name, n, e][i]["position"])))
                                 for i in range(meta["rounds"]))
                expected = list(itertools.permutations(case.engines))
                self.assertEqual(orders, Counter(expected * (meta["rounds"] // len(expected))))
        selected = set(meta["server_cpus"] + meta["client_cpus"])
        self.assertTrue(all(len(selected.intersection(group)) <= 1 for group in meta["cpu_siblings"]))
        for engine, probe in meta["probe"].items():
            self.assertEqual(probe["io_uring_enter"] > 0, engine != "tokio")
            self.assertEqual(probe["input_reads"] > 0, engine == "tokio")

    def test_chart_coverage(self):
        meta, cases, _ = report.load(self.path)
        expected = {
            "throughput": [c for c in cases if c.kind not in ("parked", "timer")],
            "latency": [c for c in cases if c.kind in ("tcp", "timer")],
            "memory": [c for c in cases if c.kind == "parked"],
            "cpu": [c for c in cases if c.name in meta["cpu_cases"]],
        }
        for chart, workloads in expected.items():
            root = ET.parse(SNAPSHOT / f"{chart}.svg").getroot()
            self.assertIsNotNone(root.find("{*}title"))
            self.assertIsNotNone(root.find("{*}desc"))
            labels = Counter(text.text for text in root.findall(".//{*}text"))
            for c in workloads:
                self.assertEqual(labels[report.NAMES[c.name]], 1 if chart == "throughput" else len(meta["workers"]))


if __name__ == "__main__":
    unittest.main()

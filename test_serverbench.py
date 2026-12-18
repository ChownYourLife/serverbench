"""Run with python3 -m unittest on Linux in a writable, disk-backed checkout."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import serverbench as bench


def run_cli(*args):
    return subprocess.run([sys.executable, "-I", bench.__file__, "--profile", "quick", *args],
                          capture_output=True, text=True, timeout=90)


class ServerBenchTests(unittest.TestCase):
    def test_rating_scale_and_missing_data(self):
        baseline = {k: v for _, refs in bench.RATING.values() for k, v in refs.items()}
        self.assertEqual(bench.rate(baseline)["overall"], 75)
        for factor, expected in [(2, 87.5), (8, 100), (1 / 128, 0)]:
            inputs = {k: v / factor if k.endswith("_us") else v * factor for k, v in baseline.items()}
            self.assertEqual(bench.rate(inputs)["overall"], expected)
        baseline["wake_p95_us"] = 0
        self.assertEqual(bench.rate(baseline)["categories"]["Scheduler"]["score"], 87.5)
        del baseline["sync_iops"]
        partial = bench.rate(baseline)
        self.assertIsNone(partial["overall"])
        self.assertEqual(partial["missing"], ["Disk"])
        self.assertNotIn("Disk", partial["categories"])

    def test_terminal_display_preserves_report(self):
        terminal = io.StringIO()
        terminal.isatty = lambda: True
        with patch.object(sys, "stdout", terminal), patch.object(sys, "argv", ["serverbench.py", "--runs", "2"]):
            with patch.dict(os.environ, {"TERM": "xterm", "COLUMNS": "80"}):
                os.environ.pop("NO_COLOR", None)
                run = bench.Benchmark(bench.arguments())
                title = "SHA-256 / 1 thread(s)"
                run.test(title, lambda: {"MiB/s": 1234.5})
                self.assertIn("\033[", terminal.getvalue())
                self.assertIn("Running 2/2", terminal.getvalue())
                self.assertIn("1,234.50 MiB/s  0.0% CV", terminal.getvalue())
                self.assertEqual(run.report["tests"][title]["samples"], [{"MiB/s": 1234.5}] * 2)
                os.environ["NO_COLOR"] = "1"
                self.assertFalse(bench.Benchmark(bench.arguments()).color)

    def test_bash_launcher(self):
        root = Path(__file__).resolve().parent
        launcher = (root / "docs/serverbench.sh").read_text()
        with tempfile.TemporaryDirectory() as folder:
            curl = Path(folder) / "curl"
            curl.write_text('#!/bin/bash\ncp "$PAYLOAD" "${!#}"\n')
            curl.chmod(0o700)
            env = dict(os.environ, PATH=folder + os.pathsep + os.environ["PATH"], TMPDIR=folder,
                       PAYLOAD=str(root / "serverbench.py"))
            for args, profile in [([], "quick"), (["full"], "full")]:
                result = subprocess.run(
                    ["bash", "-s", "--", *args, "--only", "scheduler", "--seconds", "1",
                     "--runs", "1", "--json", "-"],
                    input=launcher, text=True, capture_output=True, env=env, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report["settings"]["profile"], profile)
                self.assertIn("Scheduler", report["rating"]["categories"])
                self.assertIsNone(report["rating"]["overall"])
            env["PAYLOAD"] = str(curl)
            result = subprocess.run(["bash"], input=launcher, text=True, capture_output=True,
                                    env=env, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("checksum mismatch", result.stderr)
            self.assertEqual(list(Path(folder).iterdir()), [curl])

    def test_percentiles(self):
        delays = [i / 1e6 for i in range(100, 0, -1)]
        self.assertEqual(bench.latency(delays), {"p50 us": 50, "p95 us": 95, "p99 us": 99})

    def test_limits_include_ancestors(self):
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            child = parent / "child"
            child.mkdir()
            (child / "cpu.max").write_text("max 100000")
            (parent / "cpu.max").write_text("125000 100000")
            (parent / "memory.max").write_text(str(256 * bench.MIB))
            (parent / "memory.current").write_text(str(220 * bench.MIB))
            (parent / "memory.stat").write_text("inactive_file " + str(16 * bench.MIB))
            with patch.object(bench, "cgroup_dirs", return_value=[child, parent]):
                info = bench.limits()
            self.assertEqual(info["quota_cpus"], 1.25)
            self.assertEqual(info["memory_limit_mib"], 256)
            self.assertLessEqual(info["available_mib"], 52)

    def test_invalid_args(self):
        for args in [("--runs", "0"), ("--size-mib", "1"), ("--only", "invalid"),
                     ("--udp-mbps", "10"), ("--ip-version", "6"), ("--only", "cpu", "--peer", "example.org")]:
            self.assertEqual(run_cli(*args).returncode, 2)

    def test_report_and_cleanup(self):
        with tempfile.TemporaryDirectory(dir=".") as folder:
            path = Path(folder)
            keep = path / "data"
            keep.write_bytes(b"untouched")
            report = path / "run.json"
            result = run_cli("--only", "disk,sqlite", "--disk-dir", folder, "--size-mib", "16",
                             "--json", str(report))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            data = json.loads(report.read_text())
            self.assertIn("direct_requested", data["storage"])
            self.assertIn("sqlite", data["storage"])
            self.assertIn("SQLite", data["rating"]["categories"])
            self.assertEqual("Disk" in data["rating"]["categories"], data["storage"]["direct_requested"])
            if "fio" in data["storage"]:
                mixed = [t for name, t in data["tests"].items() if name.startswith("fio ")]
                self.assertEqual(len(mixed), 4)
                for test in mixed:
                    self.assertIn("write MiB/s", test["summary"])
            self.assertGreaterEqual(len(data["tests"]), 7)
            for test in data["tests"].values():
                self.assertEqual(len(test["samples"]), 1)
                for key, value in test["samples"][0].items():
                    self.assertEqual(test["summary"][key]["median"], value)
            self.assertEqual(report.stat().st_mode & 0o077, 0)
            self.assertNotEqual(run_cli("--json", str(keep)).returncode, 0)
            self.assertEqual(keep.read_bytes(), b"untouched")
            self.assertEqual(set(path.iterdir()), {keep, report})

    def test_failure_retains_other_results(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"COLUMNS": "44"}):
            result = run_cli("--only", "disk,network", "--disk-dir", os.path.join(folder, "absent"),
                             "--json", "-")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Finished with errors", result.stderr)
        self.assertNotIn("\033", result.stderr)
        self.assertTrue(all(len(line) <= 44 for line in result.stderr.splitlines()))
        data = json.loads(result.stdout)
        self.assertIn("disk", data["errors"])
        self.assertIsNone(data["rating"]["overall"])
        self.assertIn("Loopback", data["rating"]["categories"])
        self.assertGreater(data["tests"]["TCP loopback / bulk"]["summary"]["Gbit/s"]["median"], 0)


if __name__ == "__main__":
    unittest.main()

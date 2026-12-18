"""Run with python3 -m unittest on Linux in a writable, disk-backed checkout."""

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import serverbench as bench


def run_cli(*args):
    return subprocess.run([sys.executable, "-I", bench.__file__, "--profile", "quick", *args],
                          capture_output=True, text=True, timeout=90)


class ServerBenchTests(unittest.TestCase):
    def test_internet_and_vpn_rating(self):
        baseline = {k: v for _, refs in bench.RATING.values() for k, v in refs.items()}
        baseline.update(download_mbps=100, upload_mbps=50, ping_ms=100, jitter_ms=5,
                        chacha_mib_s=500, small_pps=400000, large_pps=350000, udp_p99_us=8)
        for vpn, weight in [(False, 20), (True, 40)]:
            result = bench.rate(baseline, vpn=vpn, internet=True)
            self.assertEqual(result["overall"], 75)
            self.assertEqual(result["categories"]["Internet"]["weight"], weight)
            self.assertEqual(sum(row["weight"] for row in result["categories"].values()), 100)
            self.assertEqual("Disk" in result["categories"], not vpn)
            lossy = bench.rate(dict(baseline, loss_pct=10), vpn=vpn, internet=True)
            self.assertEqual(lossy["overall"], 75 - 15 * weight / 100)
        del baseline["download_mbps"]
        self.assertIsNone(bench.rate(baseline, internet=True)["overall"])

    def test_site_loss_and_fallback(self):
        with patch.object(bench.http.client, "HTTPSConnection"), \
                patch.object(bench, "ping_times", return_value=[10, 14] * 9), \
                patch.object(bench, "https_transfer", side_effect=[2, 1]):
            row = bench.internet_site("example.org", 2, bytes(bench.MIB))
        self.assertEqual(row["loss_pct"], 10)
        self.assertEqual(row["ping_ms"], 12)
        self.assertEqual(row["jitter_ms"], 4)
        self.assertEqual(row["download_mbps"], row["upload_mbps"])
        with patch.object(bench.http.client, "HTTPSConnection"), \
                patch.object(bench, "ping_times", return_value=[]), \
                patch.object(bench, "https_transfer", return_value=.05):
            fallback = bench.internet_site("example.org", 1, bytes(16))
        self.assertEqual(fallback["method"], "HTTPS")
        self.assertIsNone(fallback["loss_pct"])
        self.assertEqual(fallback["ping_ms"], 50)

    def test_ping_utility_when_socket_denied(self):
        output = (b"icmp_seq=1 ttl=54 time=15.3 ms\nicmp_seq=1 ttl=54 time=16 ms (DUP!)\n"
                  b"icmp_seq=4 ttl=54 time=20 ms\n20 packets transmitted, 2 received\n")
        with patch.object(bench.socket, "socket", side_effect=PermissionError), \
                patch.object(bench.shutil, "which", return_value="/usr/bin/ping"), \
                patch.object(subprocess, "run", return_value=Mock(stdout=output)):
            self.assertEqual(bench.ping_times("127.0.0.1"), [15.3, 20])

    def test_vpn_profile_and_no_public_traffic(self):
        with patch.object(sys, "argv", ["serverbench.py", "-s", "vpn"]):
            self.assertEqual(bench.arguments().only, ["scheduler", "network", "vpn", "internet"])
        with patch.object(sys, "argv", ["serverbench.py", "--profile", "vpn", "--no-internet"]):
            self.assertEqual(bench.arguments().only, ["scheduler", "network", "vpn"])

    def test_invalid_download(self):
        conn = Mock()
        response = Mock(status=200)
        response.headers.get_content_type.return_value = "application/octet-stream"
        response.read1.side_effect = [b"too short", b""]
        conn.getresponse.return_value = bench.closing(response)
        with self.assertRaisesRegex(ValueError, "expected"):
            bench.https_transfer(conn, down=1)

    def test_location_failure_and_minimum_coverage(self):
        run = Mock(inputs={}, report={})
        run.args.profile = "quick"
        row = dict(download_mbps=10, upload_mbps=5, ping_ms=60, jitter_ms=3, loss_pct=5, method="ICMP")
        other = dict(row, download_mbps=20, loss_pct=None, method="HTTPS")
        with patch.object(bench, "internet_site", side_effect=[OSError("offline"), row, other]):
            bench.internet(run)
        self.assertEqual(run.inputs["download_mbps"], 15)
        self.assertEqual(run.inputs["loss_pct"], 5)
        self.assertEqual(len(run.report["internet"]["locations"]), 3)
        with patch.object(bench, "internet_site", side_effect=OSError("offline")):
            with self.assertRaises(RuntimeError):
                bench.internet(run)

    def test_sysbench_setup(self):
        run = Mock()
        with patch.object(os, "geteuid", return_value=1000), \
                patch.object(bench.shutil, "which", side_effect=lambda name, path: "/usr/bin/" + name), \
                patch.object(subprocess, "run", return_value=Mock(returncode=0)) as call:
            bench.install_sysbench(run)
        cmd = call.call_args.args[0]
        self.assertEqual(cmd[:4], ["/usr/bin/sudo", "-n", "--", "/usr/bin/apt-get"])
        self.assertEqual(cmd[-2:], ["install", "sysbench"])
        self.assertEqual(call.call_args.kwargs["stdin"], subprocess.DEVNULL)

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
                run.test("sysbench primes / 1 thread(s)", lambda: {"events/s": 98.76})
                self.assertIn("\033[", terminal.getvalue())
                self.assertIn("Running 2/2", terminal.getvalue())
                # What the terminal shows once each line has overwritten the live progress line.
                screen = [re.sub(r"\033\[[\d;]*[A-Za-z]", "", line.split("\r")[-1])
                          for line in terminal.getvalue().rstrip("\n").split("\n")]
                sha, primes = screen[-2:]
                self.assertRegex(sha, r"^  SHA-256 +1 thread +1,234 MiB/s +\+/-0\.0%$")
                self.assertRegex(primes, r"98\.8 events/s +\+/-0\.0%$")
                self.assertEqual(sha.index("MiB/s"), primes.index("events/s"))
                self.assertTrue(all(len(line) <= 80 for line in screen))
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
            for args, profile in [([], "quick"), (["full"], "full"), (["vpn"], "vpn")]:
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

    def test_network_cards(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pci = root / "sys/devices/pci0000:00/0000:00:03.0"
            eth0 = pci / "virtio0/net/eth0"
            wg0 = root / "sys/devices/virtual/net/wg0"
            net = root / "sys/class/net"
            for path in [eth0 / "queues/rx-0", eth0 / "queues/rx-1", eth0 / "queues/tx-0", eth0 / "queues/tx-1",
                         root / "sys/bus/pci", root / "sys/bus/virtio/drivers/virtio_net", wg0,
                         net / "lo", root / "proc/net", root / "usr/share/hwdata"]:
                path.mkdir(parents=True)
            (pci / "subsystem").symlink_to(root / "sys/bus/pci")
            (pci / "virtio0/subsystem").symlink_to(root / "sys/bus/virtio")
            (pci / "virtio0/driver").symlink_to(root / "sys/bus/virtio/drivers/virtio_net")
            (eth0 / "device").symlink_to(pci / "virtio0")
            for path, text in [(pci / "vendor", "0x1af4"), (pci / "device", "0x1000"), (eth0 / "operstate", "up"),
                               (eth0 / "mtu", "1500"), (eth0 / "speed", "-1"), (wg0 / "mtu", "1420"),
                               (net / "bonding_masters", "")]:
                path.write_text(text + "\n")
            (net / "eth0").symlink_to(eth0)
            (net / "wg0").symlink_to(wg0)
            (root / "proc/net/route").write_text(
                "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
                "wg0\t0000080A\t00000000\t0001\t0\t0\t0\t00FFFFFF\n"
                "eth0\t00000000\t0100000A\t0003\t0\t0\t100\t00000000\n")
            (root / "usr/share/hwdata/pci.ids").write_text(
                "# vendor, device and subsystem lines\n1000  Broadcom / LSI\n\t1000  53c810\n"
                "1af4  Red Hat, Inc.\n\t0fff  Other device\n\t\t1af4 0001  Subsystem\n# note\n"
                "\t1000  Virtio network device\n1b36  Red Hat, Inc.\n\t0001  QEMU PCI-PCI bridge\n")
            with patch.object(bench, "driver_info", return_value={}):
                nics = bench.interfaces(folder)
            self.assertEqual(bench.pci_model(folder, "1af4", "0001"), "")
        self.assertEqual(set(nics), {"eth0", "wg0"})
        eth = nics["eth0"]
        self.assertEqual([eth["driver"], eth["pci_id"], eth["model"]],
                         ["virtio_net", "1af4:1000", "Red Hat, Inc. Virtio network device"])
        self.assertEqual(bench.nic_summary("eth0", eth), ["eth0", "Red Hat, Inc. Virtio network device", "virtio_net",
                                                         "MTU 1500", "2 queues", "default route"])
        self.assertEqual([nics["wg0"]["virtual"], nics["wg0"]["default_route"]], [True, False])
        card = dict(eth, speed_mbps="2500", duplex="half", state="down", firmware="14.32", rx_queues=8,
                    tx_queues=4, default_route=False)
        self.assertEqual(bench.nic_summary("eno1", card)[3:], ["firmware 14.32", "2.5 Gbit/s", "half duplex",
                                                               "MTU 1500", "8 RX / 4 TX queues", "down"])
        self.assertNotIn("Mbit/s", " ".join(bench.nic_summary("eth0", dict(eth, speed_mbps="4294967295"))))
        self.assertEqual(bench.driver_info("sb-missing0"), {})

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
                     ("--udp-mbps", "10"), ("--ip-version", "6"), ("--only", "cpu", "--peer", "example.org"),
                     ("--no-internet", "--only", "internet")]:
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

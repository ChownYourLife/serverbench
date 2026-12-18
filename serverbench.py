#!/usr/bin/env python3
"""ServerBench | Linux server benchmarks with no required third-party packages."""

import argparse
import ctypes
import errno
import hashlib
import http.client
import json
import math
import mmap
import os
import platform
import random
import re
import select
import shutil
import signal
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter as clock

VERSION = "1.3"
MIB = 1024 ** 2
SUITES = ("cpu", "memory", "scheduler", "disk", "sqlite", "network")
# Runs, seconds per timed sample, disk MiB, automatic worker limit.
PROFILES = {"quick": (1, 1, 64, 2), "standard": (3, 3, 256, 8), "full": (5, 10, 1024, None),
            "vpn": (2, 2, 64, 2)}
LOCATIONS = {"Frankfurt": "fra", "New York": "nyc", "Los Angeles": "la"}
TRANSFER_MIB = {"quick": (4, 2), "standard": (8, 4), "full": (16, 4), "vpn": (4, 2)}
PROBES = 20

# Weight and 75-point references. Latencies in microseconds are lower-is-better.
RATING = {
    "CPU": (30, {"sha_single": 1000, "sha_parallel": 4000, "deflate_single": 60, "deflate_parallel": 240}),
    "Memory": (15, {"copy_mib_s": 16000, "fill_mib_s": 24000}),
    "Disk": (25, {"read_mib_s": 1000, "write_mib_s": 750, "read_iops": 12000, "sync_iops": 3000}),
    "SQLite": (15, {"lookups_s": 250000, "commits_s": 3000}),
    "Scheduler": (10, {"wake_p95_us": 200, "pipe_p50_us": 10}),
    "Loopback": (5, {"echo_p50_us": 10, "bulk_gbit_s": 25}),
}


def rate(inputs, vpn=False, internet=False):
    categories = {
        "Crypto": (40, {"chacha_mib_s": 500}),
        "UDP": (30, {"small_pps": 400000, "large_pps": 350000, "udp_p99_us": 8}),
        "Loopback": (20, RATING["Loopback"][1]),
        "Scheduler": (10, RATING["Scheduler"][1]),
    } if vpn else RATING
    if internet:
        weight = 40 if vpn else 20
        categories = {key: (w * (100 - weight) // 100, refs) for key, (w, refs) in categories.items()}
        refs = {"download_mbps": 100, "upload_mbps": 50, "ping_ms": 100, "jitter_ms": 5}
        if "loss_pct" in inputs:
            refs["loss_pct"] = 0
        categories["Internet"] = (weight, refs)
    scores = {}
    missing = []
    for category, (weight, targets) in categories.items():
        if not targets.keys() <= inputs.keys():
            missing.append(category)
            continue
        points = []
        for key, target in targets.items():
            value = inputs[key]
            if key == "loss_pct":
                points.append(max(0, 100 - 10 * value))
                continue
            latency = key.endswith(("_us", "_ms"))
            if value <= 0:
                points.append(100 if latency else 0)
                continue
            ratio = target / value if latency else value / target
            points.append(max(0, min(100, 75 + 12.5 * math.log2(ratio))))
        scores[category] = {"score": round(statistics.mean(points), 1), "weight": weight}
    total = sum(item["score"] * item["weight"] for item in scores.values()) / 100
    return {"version": 2 if internet or vpn else 1, "overall": None if missing else round(total, 1),
            "mode": "vpn" if vpn else "server", "internet": internet,
            "categories": scores, "missing": missing, "inputs": inputs}


def arguments():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Profiles      Runs   Seconds   File size   Automatic CPU workers
  quick          1         1      64 MiB   up to 2
  standard       3         3     256 MiB   up to 8 (default)
  full           5        10    1024 MiB   all available
  vpn            2         2       none   packet crypto, UDP, TCP and internet

Examples
  python3 serverbench.py --profile quick
  python3 serverbench.py --profile vpn
  python3 serverbench.py --only internet
  python3 serverbench.py --disk-dir /mnt/data --json run.json
  python3 serverbench.py --only cpu,memory --workers 16 --runs 5
  python3 serverbench.py --only network --peer 192.0.2.10 --streams 4

Run on an idle server. Tests consume real CPU, memory, I/O and bandwidth.
Disk and SQLite use private scratch files. Sequential I/O makes one whole
pass per sample. Random I/O and commits stop at time or operation limits.
Default profiles contact three public LibreSpeed sites once (18-60 MiB of
test payload). Use --no-internet to skip them. --peer adds a private iperf3
test. CPU runs try to install missing sysbench unless --no-install is set.
VPN mode requires OpenSSL speed for a complete rating. Server mode needs
direct disk I/O. Use --only for individual suites and category scores.
JSON includes hardware details and test paths. Use a new filename.""")
    parser.add_argument("--version", action="version", version="ServerBench " + VERSION)
    parser.add_argument("-s", "--profile", choices=PROFILES, default="standard")
    parser.add_argument("--only", help="comma-separated suites: " + ",".join(SUITES + ("internet", "vpn")))
    parser.add_argument("--no-internet", action="store_true", help="skip public internet tests")
    parser.add_argument("--no-install", action="store_true", help="never install sysbench")
    parser.add_argument("--runs", type=int, help="repetitions per workload (1-30)")
    parser.add_argument("--seconds", type=int, help="duration of each timed sample (1-300)")
    parser.add_argument("--workers", type=int, help="CPU and memory threads, overriding automatic limits")
    parser.add_argument("--disk-dir", type=Path, default=Path("."), help="existing test directory (default: current)")
    parser.add_argument("--size-mib", type=int, help="disk test file size in MiB (16-16384)")
    parser.add_argument("--peer", help="authorized iperf3 host for TCP upload and download")
    parser.add_argument("--ip-version", choices=["4", "6"], help="force IPv4 or IPv6 for --peer")
    parser.add_argument("--port", type=int, default=5201, help="iperf3 server port (default: 5201)")
    parser.add_argument("--streams", type=int, default=1, help="parallel TCP streams (1-32)")
    parser.add_argument("--udp-mbps", type=int, help="also test UDP each way at this many Mbit/s")
    parser.add_argument("--json", metavar="FILE", help="write JSON exclusively to a new file, or - for stdout")
    args = parser.parse_args()
    available = SUITES + ("internet", "vpn")
    if args.only is None:
        args.only = ["scheduler", "network", "vpn"] if args.profile == "vpn" else list(SUITES)
        if not args.no_internet:
            args.only.append("internet")
    else:
        args.only = [item.strip() for item in args.only.split(",")]
        if not set(args.only) <= set(available):
            parser.error("--only must contain names from " + ", ".join(available))
        if args.no_internet and "internet" in args.only:
            parser.error("cannot combine --only internet with --no-internet")
    runs, seconds, size, _ = PROFILES[args.profile]
    for key, default, low, high in [
        ("runs", runs, 1, 30), ("seconds", seconds, 1, 300), ("size_mib", size, 16, 16384),
        ("port", 5201, 1, 65535), ("streams", 1, 1, 32),
        ("workers", None, 1, 4096), ("udp_mbps", None, 1, 100000),
    ]:
        value = getattr(args, key)
        if value is None:
            setattr(args, key, default)
        elif not low <= value <= high:
            parser.error("--%s must be between %d and %d" % (key.replace("_", "-"), low, high))
    if args.peer is not None:
        if "network" not in args.only or not re.fullmatch(r"[a-zA-Z0-9_:][a-zA-Z0-9_:%.-]*", args.peer):
            parser.error("--peer requires the network suite and a hostname or IP address")
    elif args.udp_mbps or args.port != 5201 or args.streams != 1 or args.ip_version:
        parser.error("--port, --streams, --ip-version and --udp-mbps require --peer")
    if args.json is not None and not args.json:
        parser.error("--json requires a filename or -")
    if not sys.platform.startswith("linux") or sys.version_info < (3, 8):
        parser.error("Linux and Python 3.8+ are required")
    return args


def read(path):
    try:
        return Path(path).read_text(errors="replace").strip()
    except OSError:
        return ""


def counters(path):
    result = {}
    for line in read(path).splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[1].isdigit():
            result[fields[0].rstrip(":")] = int(fields[1])
    return result


def cgroup_dirs(controller):
    root = Path("/sys/fs/cgroup")
    for line in read("/proc/self/cgroup").splitlines():
        _, names, group = line.split(":", 2)
        if names and controller not in names.split(","):
            continue
        bases = [root / names, root / controller] if names else [root]
        for base in bases:
            if not base.is_dir():
                continue
            path = base / group.lstrip("/")
            if ".." in path.parts or not path.is_dir():
                path = base
            while True:
                yield path
                if path == base:
                    break
                path = path.parent


def limits():
    quotas = []
    for path in cgroup_dirs("cpu"):
        fields = read(path / "cpu.max").split()
        if not fields:
            fields = [read(path / ("cpu.cfs_" + key + "_us")) for key in ("quota", "period")]
        if len(fields) == 2 and all(x.isdigit() and int(x) > 0 for x in fields):
            quotas.append(int(fields[0]) / int(fields[1]))
    mem = counters("/proc/meminfo")
    available = mem.get("MemAvailable", mem.get("MemFree", 0)) * 1024
    caps = []
    for path in cgroup_dirs("memory"):
        cap = read(path / "memory.max") or read(path / "memory.limit_in_bytes")
        used = read(path / "memory.current") or read(path / "memory.usage_in_bytes")
        if cap.isdigit() and int(cap) < 2 ** 60 and used.isdigit():
            caps.append(int(cap))
            stats = counters(path / "memory.stat")
            reclaimable = stats.get("total_inactive_file", stats.get("inactive_file", 0))
            available = min(available, max(0, int(cap) - max(0, int(used) - reclaimable)))
    return {
        "affinity_cpus": len(os.sched_getaffinity(0)), "quota_cpus": min(quotas, default=None),
        "memory_limit_mib": min(caps) // MIB if caps else None,
        "available_mib": available // MIB, "ram_mib": mem.get("MemTotal", 0) // 1024,
        "swap_mib": mem.get("SwapTotal", 0) // 1024,
    }


def inventory():
    release = dict(line.split("=", 1) for line in read("/etc/os-release").splitlines() if "=" in line)
    info = {}
    for line in read("/proc/cpuinfo").split("\n\n")[0].splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            info[key.strip()] = value.strip()
    flags = (info.get("flags") or info.get("Features", "")).split()
    uptime = read("/proc/uptime").partition(".")[0]
    virt = "hypervisor" if "hypervisor" in flags else "unknown"
    if Path("/.dockerenv").exists():
        virt = "docker"
    elif Path("/run/.containerenv").exists():
        virt = "container"
    elif shutil.which("systemd-detect-virt"):
        try:
            virt = command(["systemd-detect-virt"], 3).strip() or virt
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            pass
    model = info.get("model name") or info.get("cpu model") or info.get("Processor")
    if not model and "CPU part" in info:
        model = "%s implementer %s part %s" % (platform.machine(), info.get("CPU implementer"), info["CPU part"])
    cpu = Path("/sys/devices/system/cpu")
    topology = {(read(p / "physical_package_id"), read(p / "core_id"))
                for p in cpu.glob("cpu[0-9]*/topology") if (p / "core_id").exists()}
    disks = {}
    for path in sorted(Path("/sys/block").glob("*")):
        if path.name.startswith(("loop", "ram", "zram")):
            continue
        sectors = read(path / "size")
        if sectors.isdigit() and int(sectors):
            disks[path.name] = {"size_gib": round(int(sectors) / 2 ** 21, 2),
                                "model": read(path / "device/model"),
                                "rotational": read(path / "queue/rotational")}
    interfaces = {}
    for path in sorted(Path("/sys/class/net").glob("*")):
        if path.name != "lo":
            interfaces[path.name] = {"state": read(path / "operstate"), "mtu": read(path / "mtu"),
                                     "speed_mbps": read(path / "speed")}
    return {
        "os": release.get("PRETTY_NAME", "Linux").strip('"'), "kernel": platform.release(),
        "arch": platform.machine(), "python": platform.python_version(), "zlib": zlib.ZLIB_RUNTIME_VERSION,
        "cpu": model or platform.machine(), "logical_cpus": os.cpu_count(),
        "uptime_seconds": int(uptime) if uptime.isdigit() else None, "virtualization": virt,
        "tcp_congestion_control": read("/proc/sys/net/ipv4/tcp_congestion_control"),
        "cpu_mhz": info.get("cpu MHz"), "virtualization_flags": sorted(set(flags) & {"vmx", "svm"}),
        "physical_cores": len(topology) or None, "sockets": len({k for k, _ in topology}) or None,
        "numa_nodes": read("/sys/devices/system/node/online"),
        "governor": read(cpu / "cpu0/cpufreq/scaling_governor"), "hypervisor_flag": "hypervisor" in flags,
        "cpu_features": sorted(set(flags) & {"aes", "sha_ni", "sha2", "avx", "avx2", "avx512f", "asimd", "sve"}),
        "system_model": read("/sys/class/dmi/id/product_name"), "page_bytes": os.sysconf("SC_PAGE_SIZE"),
        "devices": disks, "interfaces": interfaces, **limits(),
    }


def snapshot():
    cpu = read("/proc/stat").splitlines()
    ticks = [int(x) for x in cpu[0].split()[1:9]] if cpu and cpu[0].startswith("cpu ") else []
    temps = []
    for sensor in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        value = read(sensor)
        if value.isdigit() and 0 < int(value) < 150000:
            temps.append(int(value) / 1000)
    stats = next((p / "cpu.stat" for p in cgroup_dirs("cpu") if (p / "cpu.stat").exists()), None)
    return {
        "load_average": list(os.getloadavg()), "host_cpu_ticks": ticks,
        "available_mib": limits()["available_mib"], "max_thermal_zone_c": max(temps, default=None),
        "cgroup_cpu": counters(stats) if stats else {},
    }


def cpu_activity(start, end):
    ticks = [b - a for a, b in zip(start["host_cpu_ticks"], end["host_cpu_ticks"])]
    result = {}
    if len(ticks) == 8 and sum(ticks) > 0:
        for name, value in [("busy", sum(ticks[:3]) + ticks[5] + ticks[6]), ("iowait", ticks[4]), ("steal", ticks[7])]:
            result["host_" + name + "_pct"] = round(value * 100 / sum(ticks), 2)
    for name in ("nr_throttled", "throttled_usec", "throttled_time"):
        if name in start["cgroup_cpu"] and name in end["cgroup_cpu"]:
            result[name] = end["cgroup_cpu"][name] - start["cgroup_cpu"][name]
    return result


def latency(samples):
    ordered = sorted(samples)
    return {"p%d us" % p: ordered[math.ceil(len(ordered) * p / 100) - 1] * 1e6 for p in (50, 95, 99)}


def bandwidth(operation, size, workers, seconds):
    start = None

    def begin():
        nonlocal start
        start = clock()

    gate = threading.Barrier(workers, action=begin)
    stop = threading.Event()

    def worker(index):
        try:
            run = operation(index)
            run()
            gate.wait(timeout=30)
            count = 0
            while not stop.is_set() and clock() < start + seconds:
                run()
                count += 1
            return count, clock()
        except BaseException:
            gate.abort()
            raise

    with ThreadPoolExecutor(max_workers=workers) as pool:
        try:
            results = list(pool.map(worker, range(workers)))
        finally:
            stop.set()
            gate.abort()
    elapsed = max(end for _, end in results) - start
    return {"MiB/s": sum(n for n, _ in results) * size / MIB / elapsed}


def thread_counts(workers):
    return [1, workers] if workers > 1 else [1]


def install_sysbench(bench):
    system_path = "/usr/sbin:/usr/bin:/sbin:/bin"
    prefix = []
    if os.geteuid() != 0:
        sudo = shutil.which("sudo", path=system_path)
        if not sudo:
            bench.note("Automatic sysbench installation requires root or non-interactive sudo.")
            return
        prefix = [sudo, "-n", "--"]
    managers = {
        "apt-get": ["-y", "--no-install-recommends", "--no-remove", "install"],
        "dnf": ["-y", "install"], "yum": ["-y", "install"],
        "apk": ["add", "--no-cache"], "pacman": ["-S", "--needed", "--noconfirm"],
        "zypper": ["--non-interactive", "install", "--no-recommends"],
    }
    for manager, options in managers.items():
        path = shutil.which(manager, path=system_path)
        if not path:
            continue
        bench.info("Setup", f"Installing sysbench with {manager} from configured repositories.")

        def run(args):
            return subprocess.run(prefix + [path] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, errors="replace",
                                  env={**os.environ, "LC_ALL": "C", "DEBIAN_FRONTEND": "noninteractive"})

        try:
            result = run(options + ["sysbench"])
            if manager == "apt-get" and result.returncode and any(
                    s in result.stdout for s in ("Unable to locate", "no installation candidate", "Failed to fetch")):
                result = run(["update"])
                if not result.returncode:
                    result = run(options + ["sysbench"])
            if result.returncode:
                reason = result.stdout.strip().splitlines() or [f"exit {result.returncode}"]
                bench.note("sysbench installation failed. " + reason[-1][:160])
        except OSError as exc:
            bench.note(f"Could not run {manager}. {exc}")
        return
    bench.note("No supported package manager found for sysbench.")


def cipher_speed(cipher, size, seconds):
    out = command(["openssl", "speed", "-mr", "-elapsed", "-evp", cipher, "-aead",
                   "-seconds", str(seconds), "-bytes", str(size)], seconds + 15)
    match = re.search(r"^\+F:\d+:" + re.escape(cipher) + r":([\d.]+)$", out, re.I | re.M)
    if not match:
        raise ValueError("unrecognized OpenSSL speed output")
    return {"MiB/s": float(match[1]) / MIB}


def cpu(bench):
    data = random.Random(42).getrandbits(8 * MIB).to_bytes(MIB, "little")
    # Repeat adjacent 8 KiB chunks inside the DEFLATE window.
    mixed = b"".join(data[i:i + 8192] * 2 for i in range(0, MIB // 2, 8192))
    for key, title, op in [("sha", "SHA-256", lambda: hashlib.sha256(data).digest()),
                           ("deflate", "DEFLATE level 6", lambda: zlib.compress(mixed, 6))]:
        for n in thread_counts(bench.args.workers):
            result = bench.test(f"{title} / {n} thread(s)", lambda: bandwidth(
                lambda i: op, MIB, n, bench.args.seconds))
            if n == 1:
                bench.inputs[key + "_single"] = result["MiB/s"]["median"]
            if n == bench.args.workers:
                bench.inputs[key + "_parallel"] = result["MiB/s"]["median"]

    seconds = bench.args.seconds

    def aes():
        return cipher_speed("aes-256-gcm", 16384, seconds)

    def primes():
        out = command(["sysbench", "cpu", "--cpu-max-prime=10000", f"--threads={n}",
                       f"--time={seconds}", "run"], seconds + 15)
        match = re.search(r"events per second:\s+([\d.]+)", out)
        if not match:
            raise ValueError("expected sysbench 1.x CPU output")
        return {"events/s": float(match[1])}

    for tool, test in [("openssl", aes), ("sysbench", primes)]:
        if not shutil.which(tool):
            bench.note(f"Optional CPU test skipped. Install {tool} to enable it.")
            continue
        try:
            version = command([tool, "version" if tool == "openssl" else "--version"], 5)
            bench.report[tool] = version.strip()
            if tool == "openssl":
                bench.test("OpenSSL AES-256-GCM / 16 KiB", test)
            else:
                for n in thread_counts(bench.args.workers):
                    bench.test(f"sysbench primes / {n} thread(s)", test)
        except (OSError, RuntimeError, subprocess.TimeoutExpired, ValueError) as exc:
            bench.note(f"Optional {tool} test unavailable. {exc}")


def memory(bench):
    budget = min(limits()["available_mib"] // 4, 1024 if bench.args.profile == "full" else 256)
    if budget < 4:
        raise RuntimeError("insufficient free memory for the copy test")
    for n in thread_counts(min(bench.args.workers, budget // 2)):
        size = min(128, budget // (2 * n)) * MIB
        src = ctypes.create_string_buffer(size * n)
        dst = ctypes.create_string_buffer(size * n)
        ctypes.memset(src, 0x55, size * n)
        for action in ("copy", "fill"):
            def operation(i):
                target = ctypes.addressof(dst) + i * size
                source = ctypes.addressof(src) + i * size
                if action == "copy":
                    return lambda: ctypes.memmove(target, source, size)
                return lambda: ctypes.memset(target, 0xaa, size)
            result = bench.test(f"RAM {action} / {n} thread(s) / {size // MIB} MiB each",
                                lambda: bandwidth(operation, size, n, bench.args.seconds))
            if n == 1:
                bench.inputs[action + "_mib_s"] = result["MiB/s"]["median"]
        del src, dst


def scheduler(bench):
    def wakeups():
        delays = []
        end = clock() + bench.args.seconds
        while clock() < end:
            start = clock()
            time.sleep(0.001)
            delays.append(max(0, clock() - start - 0.001))
        return {**latency(delays), "max us": max(delays) * 1e6, "wakeups": len(delays)}

    def pipe_echo():
        delays = []
        echo = "import os\nwhile os.read(0, 1): os.write(1, b'x')"
        with subprocess.Popen([sys.executable, "-I", "-S", "-c", echo], bufsize=0,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            # Exclude interpreter startup from the measured round trips.
            child.stdin.write(b"x")
            if child.stdout.read(1) != b"x":
                raise OSError("pipe warm-up failed")
            end = clock() + bench.args.seconds
            while len(delays) < 100000 and clock() < end:
                start = clock()
                child.stdin.write(b"x")
                if child.stdout.read(1) != b"x":
                    raise OSError("pipe closed during test")
                delays.append(clock() - start)
        return {**latency(delays), "round trips": len(delays)}

    bench.inputs["wake_p95_us"] = bench.test("1 ms sleep overshoot", wakeups)["p95 us"]["median"]
    bench.inputs["pipe_p50_us"] = bench.test("IPC pipe echo / 2 processes", pipe_echo)["p50 us"]["median"]


def scratch(bench, size):
    directory = bench.args.disk_dir.resolve(strict=True)
    if not directory.is_dir():
        raise ValueError("--disk-dir must point to a directory")
    total, _, free = shutil.disk_usage(directory)
    if free - size < max(128 * MIB, min(total // 20, 2 * 1024 * MIB)):
        raise RuntimeError("not enough disk space including the free-space reserve")
    device = directory.stat().st_dev
    dev = f"{os.major(device)}:{os.minor(device)}"
    fs = next((line.split(" - ", 1)[1].split()[0] for line in read("/proc/self/mountinfo").splitlines()
               if line.split()[2] == dev and " - " in line), "unknown")
    if fs in ("tmpfs", "ramfs"):
        raise RuntimeError("memory-backed filesystem, choose a disk with --disk-dir")
    if "storage" not in bench.report:
        bench.report["storage"] = {"directory": str(directory), "filesystem": fs,
                                   "device": dev, "free_mib": free // MIB}
        details = [str(directory), fs, f"{free // MIB:,} MiB free"]
        if "disk" in bench.args.only:
            details.append(f"{bench.args.size_mib:,} MiB test file")
        bench.info("Volume", bench.sep.join(details))
    return tempfile.TemporaryDirectory(prefix="serverbench-", dir=directory)


def open_data(path, block, bench):
    path.touch(mode=0o600, exist_ok=False)
    try:
        fd = os.open(path, os.O_RDWR | os.O_DIRECT)
        try:
            with memoryview(block)[:4096] as probe:
                if os.pwrite(fd, probe, 0) != len(probe):
                    raise OSError("short direct I/O probe")
        except BaseException:
            os.close(fd)
            raise
        bench.report["storage"]["direct_requested"] = True
        return fd
    except OSError as error:
        if error.errno not in (errno.EINVAL, errno.EOPNOTSUPP, errno.ENOSYS):
            raise
        bench.report["storage"]["direct_requested"] = False
        bench.note("Direct I/O unavailable. Buffered reads may include page cache.")
        return os.open(path, os.O_RDWR)


def disk(bench):
    size = bench.args.size_mib * MIB
    with scratch(bench, size) as folder, mmap.mmap(-1, MIB) as buffer:
        buffer[:] = os.urandom(MIB)
        fd = open_data(Path(folder) / "data", buffer, bench)
        direct = bench.report["storage"]["direct_requested"]
        mode = "direct" if direct else "buffered"

        def sequential(write):
            if not write and not direct and hasattr(os, "posix_fadvise"):
                os.posix_fadvise(fd, 0, size, os.POSIX_FADV_DONTNEED)
            start = clock()
            for offset in range(0, size, MIB):
                if write:
                    # Vary each 4 KiB sector so deduplication cannot collapse repeated MiB blocks.
                    for i, byte in enumerate(os.urandom(4)):
                        buffer[i::4096] = bytes([byte]) * (MIB // 4096)
                    count = os.pwrite(fd, buffer, offset)
                else:
                    count = os.preadv(fd, [buffer], offset)
                if count != MIB:
                    raise OSError("short sequential I/O")
            if write:
                os.fdatasync(fd)
            elapsed = clock() - start
            return {"MiB/s": size / MIB / elapsed, "seconds": elapsed}

        def random_io(write, sync):
            rng = random.Random(42)
            delays = []
            cap = min(size // 4096, 4096 if sync else 65536)
            with memoryview(buffer)[:4096] as block:
                start = clock()
                while len(delays) < cap and clock() - start < bench.args.seconds:
                    offset = rng.randrange(size // 4096) * 4096
                    if write:
                        block[:8] = os.urandom(8)
                    before = clock()
                    count = os.pwrite(fd, block, offset) if write else os.preadv(fd, [block], offset)
                    if count != 4096:
                        raise OSError("short random I/O")
                    if sync:
                        os.fdatasync(fd)
                    delays.append(clock() - before)
                elapsed = clock() - start
            if write and not sync:
                os.fdatasync(fd)
            return {"IOPS": len(delays) / elapsed, **latency(delays), "operations": len(delays)}

        try:
            write = bench.test(f"Sequential write + flush / 1 MiB / {mode}", lambda: sequential(True))
            read = bench.test(f"Sequential read / 1 MiB / {mode}", lambda: sequential(False))
            random_read = bench.test(f"Random read / 4 KiB QD1 / {mode}", lambda: random_io(False, False))
            bench.test(f"Random write / 4 KiB QD1 / {mode}", lambda: random_io(True, False))
            sync = bench.test(f"Random write + fdatasync / 4 KiB QD1 / {mode}", lambda: random_io(True, True))
            if direct:
                bench.inputs.update(write_mib_s=write["MiB/s"]["median"], read_mib_s=read["MiB/s"]["median"],
                                    read_iops=random_read["IOPS"]["median"], sync_iops=sync["IOPS"]["median"])
        finally:
            os.close(fd)
        if direct:
            fio_mixed(bench, folder, size)


def command(argv, timeout, cwd=None):
    proc = subprocess.run(argv, capture_output=True, timeout=timeout, text=True, cwd=cwd,
                          errors="replace", env={**os.environ, "LC_ALL": "C"})
    if proc.returncode:
        reason = proc.stderr or proc.stdout
        if argv[0] == "iperf3" and proc.stdout.startswith("{"):
            reason = json.loads(proc.stdout).get("error") or reason
        raise RuntimeError(f"{argv[0]} exited {proc.returncode}: {reason.strip()[:300]}")
    return proc.stdout


def fio_mixed(bench, folder, size):
    if not shutil.which("fio") or not (version := command(["fio", "--version"], 10).strip()).startswith("fio-3."):
        bench.note("Optional QD32 workloads skipped. Install fio 3 to enable them.")
        return
    bench.report["storage"]["fio"] = version

    def sample():
        args = ["fio", "--name=mix", "--filename=data", "--allow_file_create=0", "--ioengine=libaio",
                "--direct=1", "--iodepth=32", f"--bs={block}", "--rw=randrw", "--rwmixread=70",
                "--refill_buffers=1", "--end_fsync=1", "--eta=never", "--output-format=json",
                f"--size={size}", f"--io_size={budget}", f"--runtime={bench.args.seconds}"]
        job = json.loads(command(args, bench.args.seconds + 60, cwd=folder))["jobs"][0]
        if job["error"]:
            raise RuntimeError("fio error %s" % job["error"])
        result = {}
        for op in ("read", "write"):
            stats = job[op]
            result[op + " IOPS"] = stats["iops"]
            result[op + " MiB/s"] = stats["bw"] / 1024
            if stats["total_ios"]:
                result[op + " p99 us"] = stats["clat_ns"]["percentile"]["99.000000"] / 1000
        return result

    for block, label in [(4096, "4 KiB"), (65536, "64 KiB"), (524288, "512 KiB"), (MIB, "1 MiB")]:
        budget = size if block == 4096 else min(size, 256 * MIB)
        bench.test(f"fio 70% read / 30% write / {label} QD32", sample)


def sqlite(bench):
    import sqlite3

    with scratch(bench, 32 * MIB) as folder, closing(sqlite3.connect(os.path.join(folder, "bench.db"))) as db:
        if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            raise RuntimeError("SQLite WAL mode unavailable")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE kv (k INTEGER PRIMARY KEY, v BLOB)")
        db.executemany("INSERT INTO kv VALUES (?, randomblob(512))", ((i,) for i in range(10000)))
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        bench.report["storage"]["sqlite"] = sqlite3.sqlite_version

        def queries(write):
            rng = random.Random(42)
            delays = []
            start = clock()
            cap = 2048 if write else 100000
            while len(delays) < cap and clock() - start < bench.args.seconds:
                key = (rng.randrange(10000),)
                before = clock()
                if write:
                    db.execute("UPDATE kv SET v=randomblob(512) WHERE k=?", key)
                    db.commit()
                else:
                    db.execute("SELECT v FROM kv WHERE k=?", key).fetchone()
                delays.append(clock() - before)
            elapsed = clock() - start
            return {"ops/s": len(delays) / elapsed, **latency(delays), "operations": len(delays)}

        lookup = bench.test("SQLite indexed lookup / 512 B", lambda: queries(False))
        commit = bench.test("SQLite update + commit / WAL FULL", lambda: queries(True))
        bench.inputs.update(lookups_s=lookup["ops/s"]["median"], commits_s=commit["ops/s"]["median"])


def loopback(seconds, bulk):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(5)
        with socket.create_connection(listener.getsockname(), timeout=5) as client:
            conn, peer = listener.accept()
            with conn:
                if peer != client.getsockname():
                    raise RuntimeError("unexpected loopback connection")
                for sock in (client, conn):
                    sock.settimeout(5)
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                if not bulk:
                    delays = []
                    end = clock() + seconds
                    while len(delays) < 100000 and clock() < end:
                        start = clock()
                        client.sendall(b"x")
                        conn.sendall(conn.recv(1))
                        if client.recv(1) != b"x":
                            raise OSError("loopback connection closed")
                        delays.append(clock() - start)
                    return {**latency(delays), "round trips": len(delays)}

                def receive():
                    count = 0
                    buffer = bytearray(256 * 1024)
                    while True:
                        n = conn.recv_into(buffer)
                        if not n:
                            return count
                        count += n

                block = os.urandom(256 * 1024)
                with ThreadPoolExecutor(max_workers=1) as pool:
                    received = pool.submit(receive)
                    start = clock()
                    try:
                        while clock() - start < seconds:
                            client.sendall(block)
                    finally:
                        client.shutdown(socket.SHUT_WR)
                    count = received.result()
                    return {"Gbit/s": count * 8 / 1e9 / (clock() - start)}


def network(bench):
    args = bench.args
    echo = bench.test("TCP loopback / 1 byte echo", lambda: loopback(args.seconds, False))
    bulk = bench.test("TCP loopback / bulk", lambda: loopback(args.seconds, True))
    bench.inputs.update(echo_p50_us=echo["p50 us"]["median"], bulk_gbit_s=bulk["Gbit/s"]["median"])
    if not args.peer:
        if "internet" not in args.only:
            bench.note("Local TCP only. Add the internet suite or supply --peer HOST for a real path.")
        return
    if not shutil.which("iperf3"):
        raise RuntimeError("--peer needs iperf3 installed on the client and listening on the peer")
    bench.report["iperf3"] = command(["iperf3", "--version"], 5).splitlines()[0]

    def transfer(reverse, udp):
        # Allow a single-session peer to release its previous control connection.
        time.sleep(0.5)
        cmd = ["iperf3", "-c", args.peer, "-p", str(args.port), "-t", str(args.seconds), "-J"]
        if args.ip_version:
            cmd.append("-" + args.ip_version)
        if reverse:
            cmd.append("-R")
        if udp:
            cmd.extend(["-u", "-b", f"{args.udp_mbps}M"])
        else:
            cmd.extend(["-P", str(args.streams)])
        report = json.loads(command(cmd, args.seconds + 25))
        if "error" in report:
            raise RuntimeError(report["error"])
        end = report["end"]
        if udp:
            receiver = end.get("sum_received") or end["sum"]
            return {"Mbit/s": receiver["bits_per_second"] / 1e6,
                    "jitter ms": receiver["jitter_ms"], "loss %": receiver["lost_percent"]}
        result = {"Mbit/s": end["sum_received"]["bits_per_second"] / 1e6}
        rtts = [s["sender"]["mean_rtt"] for s in end.get("streams", []) if s.get("sender", {}).get("mean_rtt")]
        if rtts:
            result["mean RTT ms"] = statistics.mean(rtts) / 1000
        if "retransmits" in end["sum_sent"]:
            result["retransmits"] = end["sum_sent"]["retransmits"]
        return result

    for udp in ([False, True] if args.udp_mbps else [False]):
        for reverse in (False, True):
            label = "UDP" if udp else "TCP"
            direction = "download" if reverse else "upload"
            bench.test(f"iperf3 {label} {direction}", lambda: transfer(reverse, udp))


def udp_echo(size, seconds):
    payload = os.urandom(size)
    delays = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client, \
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
        for sock in (client, server):
            sock.bind(("127.0.0.1", 0))
            sock.settimeout(2)
        client.connect(server.getsockname())
        server.connect(client.getsockname())
        start = clock()
        while len(delays) < 100000 and clock() - start < seconds:
            before = clock()
            client.send(payload)
            server.send(server.recv(size))
            if client.recv(size) != payload:
                raise OSError("UDP echo mismatch")
            delays.append(clock() - before)
        pps = 2 * len(delays) / (clock() - start)
    return {"packets/s": pps, "Mbit/s": pps * size * 8 / 1e6, **latency(delays)}


def vpn(bench):
    for size, key in [(64, "small_pps"), (1200, "large_pps")]:
        result = bench.test(f"UDP loopback echo / {size} B", lambda: udp_echo(size, bench.args.seconds))
        bench.inputs[key] = result["packets/s"]["median"]
        if size == 1200:
            bench.inputs["udp_p99_us"] = result["p99 us"]["median"]
    if not shutil.which("openssl"):
        bench.note("OpenSSL is missing. Packet encryption and the overall VPN rating are unavailable.")
        return
    bench.report["openssl"] = command(["openssl", "version"], 5).strip()
    for size in (64, 1200):
        result = bench.test(f"ChaCha20-Poly1305 / {size} B",
                            lambda: cipher_speed("chacha20-poly1305", size, bench.args.seconds))
        if size == 1200:
            bench.inputs["chacha_mib_s"] = result["MiB/s"]["median"]


def ping_times(address):
    ipv6 = ":" in address
    family = socket.AF_INET6 if ipv6 else socket.AF_INET
    proto = socket.IPPROTO_ICMPV6 if ipv6 else socket.IPPROTO_ICMP
    sent = {}
    replies = {}
    token = os.urandom(16)
    try:
        sock = socket.socket(family, socket.SOCK_DGRAM, proto)
    except PermissionError:
        # Some systems grant echo privileges only to the installed ping utility.
        if not shutil.which("ping"):
            return []
        try:
            proc = subprocess.run(["ping", "-n", "-c", str(PROBES), "-i", "0.2", "-w", "7", address],
                                  capture_output=True, timeout=9, env={**os.environ, "LC_ALL": "C"})
        except subprocess.TimeoutExpired:
            return []
        if f"\n{PROBES} packets transmitted".encode() not in proc.stdout:
            return []
        for seq, ms in re.findall(rb"icmp_seq=(\d+).*?time[=<]([\d.]+)\s*ms", proc.stdout):
            replies.setdefault(int(seq), float(ms))
        return [replies[i] for i in sorted(replies)][:PROBES]
    with sock:
        sock.connect((address, 0))
        for seq in range(PROBES):
            packet = struct.pack("!BBHHH", 128 if ipv6 else 8, 0, 0, 0, seq) + token
            sent[seq] = clock()
            sock.send(packet)
            deadline = sent[seq] + (1.5 if seq == PROBES - 1 else 0.2)
            while len(replies) < PROBES:
                remaining = deadline - clock()
                if remaining <= 0 or not select.select([sock], [], [], remaining)[0]:
                    break
                data = sock.recv(256)
                if data[8:] != token or data[0] != (129 if ipv6 else 0):
                    continue
                number = int.from_bytes(data[6:8], "big")
                if number in sent:
                    replies.setdefault(number, (clock() - sent[number]) * 1000)
    return [replies[i] for i in sorted(replies)]


def https_transfer(conn, down=0, payload=None):
    path = "/backend/garbage.php?ckSize=" + str(down) if down else "/backend/empty.php"
    if conn.sock is None:
        conn.connect()
    start = clock()
    conn.request("POST" if payload is not None else "GET", path, body=payload,
                 headers={"Content-Type": "application/octet-stream", "Cache-Control": "no-cache"})
    with conn.getresponse() as response:
        if response.status != 200:
            raise OSError(f"HTTP {response.status}")
        if down and response.headers.get_content_type() != "application/octet-stream":
            raise ValueError("unexpected speed test content type")
        expected = down * MIB
        received = 0
        while received <= expected:
            if clock() - start > 30:
                raise TimeoutError("transfer exceeded 30 seconds")
            chunk = response.read1(min(65536, expected + 1 - received))
            if not chunk:
                break
            received += len(chunk)
        if received != expected:
            raise ValueError(f"expected {expected} bytes, got {received}")
    return clock() - start


def connection_stats(sock):
    if sock is None:
        return {}
    try:
        info = sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_INFO, 104)
    except OSError:
        return {}
    if len(info) != 104:
        return {}
    # Linux struct tcp_info exposes tcpi_pmtu and tcpi_total_retrans at bytes 60 and 100.
    mtu, retransmits = struct.unpack_from("=I36xI", info, 60)
    return {"path_mtu": mtu, "tcp_retransmits": retransmits}


def internet_site(host, down, upload):
    with closing(http.client.HTTPSConnection(host, timeout=12)) as conn:
        try:
            conn.connect()
        except (socket.timeout, socket.gaierror, ConnectionError):
            conn.close()
            conn.connect()
        address = conn.sock.getpeername()[0]
        try:
            samples = ping_times(address)
        except OSError:
            samples = []
        received = len(samples)
        # Silence may mean ICMP filtering, so keep unknown packet loss out of the score.
        if received < 2:
            samples = [https_transfer(conn) * 1000 for _ in range(6)]
        jitter = statistics.mean(abs(b - a) for a, b in zip(samples, samples[1:]))
        download_time = https_transfer(conn, down=down)
        upload_time = https_transfer(conn, payload=upload)
        tcp = connection_stats(conn.sock)
    return {"download_mbps": down * MIB * 8 / download_time / 1e6,
            "upload_mbps": len(upload) * 8 / upload_time / 1e6,
            "ping_ms": statistics.median(samples), "jitter_ms": jitter,
            "method": "ICMP" if received >= 2 else "HTTPS", "icmp_replies": received,
            "loss_pct": 100 * (PROBES - received) / PROBES if received else None, **tcp}


def internet(bench):
    down, up = TRANSFER_MIB[bench.args.profile]
    upload = os.urandom(up * MIB)
    sites = {}
    bench.report["internet"] = {"download_mib": down, "upload_mib": up, "icmp_probes": PROBES, "locations": sites}
    complete = []
    for city, code in LOCATIONS.items():
        host = f"{code}.speedtest.clouvider.net"
        bench.info("Testing", f"{city}  /  {host}")
        try:
            row = internet_site(host, down, upload)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            sites[city] = {"host": host, "error": str(exc)}
            bench.note(f"{city} unavailable. {exc}")
            continue
        sites[city] = {"host": host, **row}
        complete.append(row)
        bench.pair(city, f"Down {row['download_mbps']:.2f}  /  Up {row['upload_mbps']:.2f} Mbit/s")
        loss = "loss N/A" if row["loss_pct"] is None else f"loss {row['loss_pct']:.1f}%"
        bench.info(row["method"], bench.sep.join([f"ping {row['ping_ms']:.2f} ms",
                                                f"jitter {row['jitter_ms']:.2f} ms", loss]))
        if "path_mtu" in row:
            bench.info("TCP", bench.sep.join([f"path MTU {row['path_mtu']} B",
                                              count(row["tcp_retransmits"], "retransmit")]))
    if any(row["method"] == "HTTPS" for row in complete):
        bench.note("Insufficient ICMP replies on some paths. HTTPS measures application latency. Unknown loss is excluded.")
    if len(complete) < 2:
        raise RuntimeError("the internet rating needs at least two successful locations")
    for key in ("download_mbps", "upload_mbps", "ping_ms", "jitter_ms"):
        bench.inputs[key] = statistics.median(row[key] for row in complete)
    losses = [row["loss_pct"] for row in complete if row["loss_pct"] is not None]
    if losses:
        bench.inputs["loss_pct"] = statistics.mean(losses)


def count(n, label):
    if isinstance(n, float) and n.is_integer():
        n = int(n)
    return f"{n:,} {label}" + ("" if n == 1 else "s")


def metric(key, value):
    number = f"{value:,}" if isinstance(value, int) else f"{value:,.2f}"
    if key == "seconds":
        return f"{value * 1000:,.2f} ms" if value < 1 else f"{number} s"
    if key == "loss %":
        return f"loss {number}%"
    if key in ("operations", "round trips", "wakeups", "retransmits"):
        return count(value, "op" if key == "operations" else key[:-1])
    name, _, unit = key.rpartition(" ")
    return f"{name} {number} {unit}".strip()


class Benchmark:
    def __init__(self, args):
        self.args = args
        self.inputs = {}
        self.stream = sys.stderr if args.json == "-" else sys.stdout
        tty = self.stream.isatty() and os.environ.get("TERM") != "dumb"
        self.color = tty and "NO_COLOR" not in os.environ
        self.unicode = tty and (self.stream.encoding or "").lower() in ("utf-8", "utf8")
        self.width = max(20, min(shutil.get_terminal_size().columns - 4, 92))
        self.sep = ("·" if self.unicode else "|").center(5 if self.width >= 72 else 3)
        info = inventory()
        capacity = min(info["affinity_cpus"], math.ceil(info["quota_cpus"] or info["affinity_cpus"]))
        cap = PROFILES[args.profile][3]
        args.workers = args.workers or min(cap or capacity, capacity)
        self.report = {
            "version": VERSION, "started_utc": datetime.now(timezone.utc).isoformat(),
            "settings": {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items() if k != "json"},
            "system": info, "before": snapshot(), "tests": {}, "notes": [], "errors": {},
        }

    def paint(self, text, style):
        return f"\033[{style}m{text}\033[0m" if self.color and style else text

    def show(self, message=""):
        print("  " + message if message else "", file=self.stream, flush=True)

    def rule(self, label=""):
        prefix = label + "  " if label else ""
        line = ("─" if self.unicode else "-") * (self.width - len(prefix))
        self.show(self.paint(prefix, "1;36") + self.paint(line, "2"))

    def wrap(self, text, width):
        line = ""
        for field in text.split(self.sep):
            if line and len(line + self.sep + field) > width:
                yield line
                line = ""
            if len(field) > width:
                parts = textwrap.wrap(field, width) or [""]
                yield from parts[:-1]
                field = parts[-1]
            line = line + self.sep + field if line else field
        yield line

    def info(self, label, text, style="2"):
        text = "".join(c if c.isprintable() else " " for c in text)
        for i, line in enumerate(self.wrap(text, self.width - 11)):
            self.show(self.paint(f"{label if i == 0 else '':<11}", style) + line)

    def pair(self, left, right, left_style="", right_style="1;32"):
        gap = self.width - len(left) - len(right)
        if gap >= 2:
            self.show(self.paint(left, left_style) + " " * gap + self.paint(right, right_style))
        else:
            for line in self.wrap(left, self.width):
                self.show(self.paint(line, left_style))
            for line in self.wrap(right, self.width):
                self.show(self.paint(line.rjust(self.width), right_style))

    def note(self, message):
        self.report["notes"].append(message)
        self.info("Note", message, "33")

    def result(self, title, summary):
        key = next(iter(summary))
        name, _, detail = title.rpartition(" / ") if key == "read IOPS" else title.partition(" / ")
        detail = detail.replace(" / ", " · " if self.unicode else " / ")
        values = {k: metric(k, s["median"]) for k, s in summary.items()}
        if self.unicode:
            values = {k: v.replace(" us", " µs") for k, v in values.items()}
        primary = values.pop(key)
        if "seconds" in values:
            detail += " in " + values.pop("seconds")
        if self.args.runs > 1:
            primary += f"  {summary[key]['cv_pct']:.1f}% CV"
        label = name
        extras = list(values.values())
        if detail:
            room = self.width - len(detail) - len(primary) - 2
            if room < len(name) + 2:
                extras.insert(0, detail)
            else:
                label = name.ljust(27 if room >= 27 else len(name) + 2) + detail
        self.pair(label, primary)
        if extras:
            for line in self.wrap(self.sep.join(extras), self.width - 3):
                self.show(self.paint("   " + line, "2"))

    def test(self, title, sample):
        results = []
        self.report["tests"][title] = {"samples": results}
        display = re.sub(r"(\d+) thread\(s\)", lambda m: count(int(m[1]), "thread"), title)
        try:
            for i in range(self.args.runs):
                if self.color:
                    step = f"  Running {i + 1}/{self.args.runs}   {display}"
                    print("\r\033[K" + self.paint(step[:self.width], "33"), end="", file=self.stream, flush=True)
                values = sample()
                if not values or not all(math.isfinite(x) for x in values.values()):
                    raise ValueError("invalid result")
                results.append(values)
        finally:
            if self.color:
                print("\r\033[K", end="", file=self.stream, flush=True)
        summary = {}
        for key in dict.fromkeys(k for row in results for k in row):
            data = [run[key] for run in results if key in run]
            mean = statistics.mean(data)
            summary[key] = {"median": statistics.median(data), "min": min(data), "max": max(data),
                            "cv_pct": statistics.pstdev(data) * 100 / mean if mean else 0}
        self.report["tests"][title]["summary"] = summary
        self.result(display, summary)
        return summary

    def show_rating(self):
        is_vpn = self.args.profile == "vpn" or "vpn" in self.args.only
        rating = self.report["rating"] = rate(self.inputs, is_vpn, "internet" in self.args.only)
        self.show()
        self.rule("VPN RATING" if is_vpn else "SERVER RATING")
        for label, item in rating["categories"].items():
            score = item["score"]
            width = max(0, min(self.width - 30, 40))
            filled = round(score * width / 100)
            bar = ("█" if self.unicode else "#") * filled + ("░" if self.unicode else "-") * (width - filled)
            self.pair(f"{label:<11}{bar}", f"{score:.1f} / 100", "", "1;36")
        if rating["missing"]:
            self.info("Unrated", "Missing " + ", ".join(rating["missing"]), "33")
            if self.report.get("storage", {}).get("direct_requested") is False:
                self.info("Disk", "Buffered results are excluded from the rating.")
        else:
            label = "VPN rating" if is_vpn else "ServerBench rating"
            self.pair(label if rating["internet"] else label + " (local)", f"{rating['overall']:.1f} / 100", "1")
            self.info("Scale", "Compare matching profiles, locations and probe methods.")

    def run(self):
        args = self.args
        if "cpu" in args.only and not args.no_install and not shutil.which("sysbench"):
            install_sysbench(self)
            self.report["before"] = snapshot()
        start = clock()
        info = self.report["system"]
        self.show()
        logo = "▂▄▆█  " if self.unicode else ""
        settings = self.sep.join([args.profile.upper(), count(args.workers, "worker"),
                                  count(args.runs, "run"), f"{args.seconds}s per sample"])
        self.pair(f"{logo}ServerBench  v{VERSION}", settings, "1;36", "1")
        self.rule()
        self.info("System", self.sep.join([info["os"], "Linux " + info["kernel"], info["arch"]]))
        self.info("Processor", info["cpu"])
        features = info["cpu_features"] + info["virtualization_flags"]
        if info["cpu_mhz"]:
            features.append(info["cpu_mhz"] + " MHz")
        if features:
            self.info("Features", ", ".join(features))
        host = [info["virtualization"], f"{info['swap_mib']:,} MiB swap"]
        if info["uptime_seconds"] is not None:
            hours, minutes = divmod(info["uptime_seconds"] // 60, 60)
            host.append(f"up {hours // 24}d {hours % 24}h {minutes}m")
        self.info("Host", self.sep.join(host))
        self.info("Load", "  ".join(f"{n:.2f}" for n in self.report["before"]["load_average"]) + "  (1 / 5 / 15 min)")
        if info["tcp_congestion_control"]:
            self.info("TCP", info["tcp_congestion_control"] + " congestion control")
        if "internet" in args.only:
            budget = sum(TRANSFER_MIB[args.profile]) * len(LOCATIONS)
            self.info("Internet", f"{len(LOCATIONS)} public locations, {budget} MiB test payload total")
        quota = info["quota_cpus"] or "unknown/unlimited"
        self.info("CPU", self.sep.join([count(info["affinity_cpus"], "CPU") + " allowed", f"quota {quota}"]))
        limit = f"{info['memory_limit_mib']:,} MiB" if info["memory_limit_mib"] is not None else "unknown/unlimited"
        self.info("Memory", self.sep.join([f"{info['ram_mib']:,} MiB host", f"{info['available_mib']:,} MiB available",
                                          f"limit {limit}"]))
        if args.runs > 1:
            self.info("Results", "Medians across runs. CV shows variation in the main result.")
        if args.peer:
            peer = [args.peer, f"port {args.port}", count(args.streams, "TCP stream")]
            if args.ip_version:
                peer.append("IPv" + args.ip_version)
            self.info("Peer", self.sep.join(peer))
        errors = self.report["errors"]
        section = 0
        try:
            for name, run in [("cpu", cpu), ("memory", memory), ("scheduler", scheduler),
                              ("disk", disk), ("sqlite", sqlite), ("network", network),
                              ("vpn", vpn), ("internet", internet)]:
                if name not in args.only:
                    continue
                section += 1
                self.show()
                self.rule(f"{section:02}  {name.upper()}")
                try:
                    if name == "cpu" and limits()["available_mib"] < args.workers * 4 + 16:
                        raise RuntimeError("insufficient free memory, reduce --workers")
                    run(self)
                except Exception as exc:
                    errors[name] = f"{type(exc).__name__}: {exc}"
                    self.info("ERROR", errors[name], "1;31")
        except KeyboardInterrupt:
            errors["interrupted"] = "run interrupted"
        self.report["after"] = snapshot()
        self.report["activity"] = cpu_activity(self.report["before"], self.report["after"])
        self.report["elapsed_seconds"] = clock() - start
        activity = self.report["activity"]
        completed = sum("summary" in item for item in self.report["tests"].values())
        completed += sum("download_mbps" in site for site in self.report.get("internet", {}).get("locations", {}).values())
        self.show_rating()
        self.show()
        self.rule()
        status = "Finished with errors" if errors else "Complete"
        if "interrupted" in errors:
            status = "Interrupted"
        if self.unicode:
            status = ("!  " if errors else "✓  ") + status
        totals = self.sep.join([count(completed, "workload"), f"{self.report['elapsed_seconds']:.1f} s",
                                count(len(errors), "error")])
        self.pair(status, totals, "1;31" if errors else "1;32", "1")
        if "host_busy_pct" in activity:
            self.info("Host CPU", self.sep.join([f"{activity['host_busy_pct']}% busy",
                                                f"{activity['host_iowait_pct']}% I/O wait",
                                                f"{activity['host_steal_pct']}% steal"]))
        if "nr_throttled" in activity:
            text = count(activity["nr_throttled"], "throttled period")
            if activity.get("throttled_usec") or activity.get("throttled_time"):
                seconds = activity.get("throttled_usec", 0) / 1e6 + activity.get("throttled_time", 0) / 1e9
                text += self.sep + metric("seconds", seconds) + " throttled"
            self.info("Cgroup", text)
        return 130 if "interrupted" in errors else int(bool(errors))


def main():
    args = arguments()
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    bench = Benchmark(args)
    if not args.json:
        return bench.run()
    if args.json == "-":
        result = bench.run()
        print(json.dumps(bench.report, indent=2, allow_nan=False))
        return result
    fd = os.open(args.json, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        result = bench.run()
        json.dump(bench.report, output, indent=2, allow_nan=False)
        output.write("\n")
    bench.info("Report", args.json, "1;36")
    return result


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except OSError as exc:
        sys.exit(f"ServerBench: {exc}")

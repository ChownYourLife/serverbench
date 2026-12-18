# ServerBench

Benchmark CPU, memory, scheduling, disk, SQLite and networking on Linux. Get a [server rating out of 100](#server-rating) and a breakdown by category. No root privileges or pip packages required.

## Quick start

Run the quick profile from a writable, disk-backed directory on an idle server.

```sh
curl -fsSL https://chownyourlife.github.io/serverbench/ | bash
```

For repeated measurements or a longer run with a JSON report, pass the profile after `bash -s`.

```sh
curl -fsSL https://chownyourlife.github.io/serverbench/ | bash -s standard
curl -fsSL https://chownyourlife.github.io/serverbench/ | bash -s full --json run.json
```

The [Bash launcher](docs/serverbench.sh) needs curl, sha256sum and Python 3.8+. It downloads the [pinned benchmark](https://raw.githubusercontent.com/ChownYourLife/serverbench/631bafd4972cc2dfc6c1c2a7584314962491aee2/serverbench.py), checks its SHA-256 digest and removes the temporary download on exit. The launcher URL tracks the current release. To inspect the pinned code first, use the download instructions below.

**The benchmarks generate real CPU load and disk writes.** Choose a maintenance window for production hosts.

### Profiles

| Profile | Runs per workload | Timed sample | Disk file | Automatic worker limit |
| --- | ---: | ---: | ---: | ---: |
| `quick` (Bash default) | 1 | 1 s | 64 MiB | 2 |
| `standard` (Python default) | 3 | 3 s | 256 MiB | 8 |
| `full` | 5 | 10 s | 1 GiB | All available |

Automatic CPU workers respect process affinity and round a visible fractional cgroup CPU quota up to the next whole worker. Memory tests can use fewer workers on small machines. The script runs both single-threaded and parallel tests when multiple workers are available.

### Optional tools

The local rating works without extra benchmark packages. If available, OpenSSL adds AES-256-GCM, sysbench 1.x adds prime-number tests, and fio 3 adds four mixed disk tests. For remote network tests, install iperf3 on both hosts and specify a peer. ServerBench never installs packages or submits results.

### Download and inspect first

```sh
curl -fSsL https://raw.githubusercontent.com/ChownYourLife/serverbench/631bafd4972cc2dfc6c1c2a7584314962491aee2/serverbench.py -o serverbench.py
echo '2ce53e75968d7163bf32bd6284fc872187a3e15dd8ff144e34a2de5361840513  serverbench.py' | sha256sum -c -
less serverbench.py
python3 -I serverbench.py --help
```

## Common runs

```sh
# Measure a particular filesystem and save all samples
python3 -I serverbench.py --disk-dir /mnt/data --json run.json

# Skip disk and database writes
python3 -I serverbench.py --only cpu,memory,scheduler,network

# Repeat the same workload on two servers with fixed settings
python3 -I serverbench.py --only cpu,memory --workers 4 --seconds 5 --runs 5

# Increase the storage working set to 2 GiB
python3 -I serverbench.py --only disk,sqlite --size-mib 2048 --disk-dir /mnt/data

# Emit JSON on stdout and progress on stderr
python3 -I serverbench.py --profile quick --json -
```

Use a new report filename. ServerBench creates reports with owner-only permissions and refuses to overwrite an existing file. Reports include system details, interface names, filesystem paths and any peer you specify. Review those fields before sharing. The script never uploads reports or installs tools.

## Server rating

The terminal shows six category scores and a weighted total out of 100. JSON saves the same information under `rating`, including the formula version, median inputs, weights and missing categories. Use the same profile, worker count, duration and disk size when comparing hosts. Prefer repeated measurements on idle machines.

**Version 1 uses fixed reference targets.** These are ServerBench design choices. A score of 75 means performance at the reference level on average. It does not mean the host beats 75% of servers. The score measures the workloads below and cannot predict uptime, application performance or internet quality.

| Category | Weight | Reference values for 75 points |
| --- | ---: | --- |
| CPU | 30% | SHA-256 at 1,000 / 4,000 MiB/s and DEFLATE at 60 / 240 MiB/s, single / configured workers |
| Memory | 15% | Single-thread copy at 16,000 MiB/s and fill at 24,000 MiB/s |
| Disk | 25% | Sequential read at 1,000 MiB/s and write with flush at 750 MiB/s. 4 KiB QD1 random read at 12,000 IOPS and random write with fdatasync at 3,000 IOPS |
| SQLite | 15% | 250,000 indexed lookups/s and 3,000 commits/s |
| Scheduler | 10% | 200 µs p95 sleep overshoot and 10 µs p50 round trip between two processes |
| Loopback | 5% | 10 µs p50 TCP echo and 25 Gbit/s local TCP throughput |

For throughput, divide the measured median by its reference. For latency, divide the reference by the measured median. Score each ratio with `clamp(75 + 12.5 × log2(ratio), 0, 100)`. A twofold improvement earns 12.5 points before the cap. A zero throughput earns 0 and zero measured latency earns 100. Average the metrics within each category, round to one decimal, then take the weighted mean and round again. With a single worker, the same CPU measurement represents both single-thread speed and total tested capacity.

**Partial runs** show only complete categories. If any category is missing, `rating.overall` is `null`. Buffered disk results are excluded because they may measure the page cache. Choose a filesystem supporting direct I/O for a complete rating. Extra tools, multi-thread memory tests and remote network measurements have no weight, so they can be compared separately.

## What the numbers mean

In an interactive terminal, the current workload and run number update in place. Each section shows the main measurement on the right, with latency percentiles and operation counts below. The layout adapts to narrow terminals. Set `NO_COLOR=1` to disable ANSI styling and live updates. Redirected output is plain text, and `--json -` keeps the display on stderr.

| Suite | Workload | How to read it |
| --- | --- | --- |
| `cpu` | SHA-256 and DEFLATE level 6 on fixed 1 MiB inputs, with a warm-up per worker | Higher input MiB/s is better. CPU extensions and library versions affect results. |
| `cpu` with OpenSSL or sysbench | AES-256-GCM using 16 KiB buffers and a [TLS-like sequence](https://docs.openssl.org/3.0/man1/openssl-speed/), or [sysbench primes](https://github.com/akopytov/sysbench/blob/master/src/tests/cpu/sb_cpu.c) up to 10,000 | Compare encryption MiB/s and prime-test events/s with matching tool versions. |
| `memory` | Native memory copy and fill on separate regions, warmed before timing | MiB/s counts payload bytes once. Compare like-sized buffers. Small regions may fit in cache. |
| `scheduler` | Repeated 1 ms sleeps and a one-byte pipe echo between two processes | Lower overshoot and round-trip latency are better. The echo includes Python, system calls and scheduling. |
| `disk` | Sequential 1 MiB reads and writes, 4 KiB random reads, writes and per-write sync at queue depth 1 | Compare MiB/s, IOPS and latency in microseconds. The sequential write includes the final flush. |
| `disk` with fio 3 | 4 KiB, 64 KiB, 512 KiB and 1 MiB random 70% reads and 30% writes at requested queue depth 32, Linux libaio | Compare read and write IOPS, MiB/s and p99 completion latency separately. Requires direct I/O. |
| `sqlite` | Indexed lookups and single-row commits with 10,000 rows, 512-byte values, WAL and FULL synchronization | Higher operations/s and lower tail latency are better. Includes Python and SQLite overhead. |
| `network` | One-byte TCP echo and bulk TCP transfer over IPv4 loopback | Measures the local TCP stack and process overhead. Use a peer to measure the link. |

The console shows the median of each metric across runs. CV is the population standard deviation divided by the mean, displayed as a percentage for the first metric. Large variation warrants another run on a quieter server. Percentiles are computed per sample before taking the median. JSON retains individual runs, minimums, maximums, CV, system inventory and before/after snapshots. Host CPU activity and load can include work outside the current container. Check throttling and CPU steal when comparing machines.

The header shows uptime, load averages, detected virtualization, swap, available CPU features, CPU frequency when exposed and the TCP congestion control algorithm. Containers can expose host-level information. CPU frequency is a snapshot.

### Storage limits

- Scratch files live in private temporary directories under `--disk-dir` (default current directory). Existing files and raw devices are never used as test targets. Known tmpfs and ramfs mounts are rejected. The free-space reserve is 5% of the filesystem, clamped to 128 MiB–2 GiB.
- Each sequential sample makes one complete pass over the configured size. Each 4 KiB QD1 random sample stops at the time limit, one file's worth of operations or 65,536 operations, whichever comes first. Per-write sync stops at 4,096 operations. SQLite caps each sample at 100,000 reads or 2,048 commits.
- Each optional fio sample stops at the file size or time limit. The three larger block sizes each have an additional 256 MiB transfer cap per sample. With small files, some large-block runs may be too short to reflect sustained performance.
- The file size controls space usage. Multiple write passes, SQLite journaling and filesystem behavior can make total writes much larger. Total run time depends on the number of workloads, repetitions and storage speed.
- ServerBench requests direct I/O and labels a buffered fallback when direct I/O is unavailable. Filesystem, hypervisor and controller caches may affect either mode. Compare equivalent mount types and I/O modes. Choose a larger file for fast storage.

## Measure a real network path

Use a second host you control with iperf3 installed on both machines. Restrict access to the test client. Start the server on the peer's test interface, replacing the example IP with its own address.

```sh
iperf3 -s -B 192.0.2.10
```

On the client, substitute the same peer address. TCP runs upload and download separately and can saturate the link. The optional UDP test adds both directions at the requested rate and reports receiver throughput, loss and jitter. Only use rates suitable for your network and traffic allowance.

```sh
python3 -I serverbench.py --only network --peer 192.0.2.10 --streams 4
python3 -I serverbench.py --only network --peer 192.0.2.10 --udp-mbps 50 --seconds 5
python3 -I serverbench.py --only network --peer 2001:db8::10 --ip-version 6
```

Use `--ip-version 4` or `--ip-version 6` to select the [iperf3 address family](https://software.es.net/iperf/invoking.html) for a peer. The default port is 5201. Use `--port` on the client and `-p` on the peer to change it. Stop the peer with Ctrl+C after testing. Without `--peer`, all benchmark network traffic stays on loopback.

## Related benchmarks

The workload selection draws on the [YABS disk size sweep](https://github.com/masonr/yet-another-bench-script/blob/master/yabs.sh), [Bench.sh system inventory](https://github.com/teddysun/across/blob/master/bench.sh), [nench CPU and network checks](https://github.com/n-st/nench) and [UnixBench pipe tests](https://github.com/kdlucas/byte-unixbench). ServerBench uses its own timings, I/O mix and scoring formula. Compare results within the same benchmark and version.

## Verification

Run `python3 -m unittest -v` from a writable, disk-backed checkout on Linux. Tests use a temporary 16 MiB file and local TCP. No external peer is needed.

Exit status is 0 for success, 1 for a failed suite or report I/O error, 2 for invalid arguments and 130 for an interrupted run. A failed suite leaves other suites enabled. Missing optional fio is reported as a skip.

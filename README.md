# ServerBench

Benchmark a Linux server or a VPN host and get a [rating out of 100](#server-rating). Both modes include public internet tests in Frankfurt, New York and Los Angeles. No second server or pip packages are needed.

## Quick start

Run the quick profile from a writable, disk-backed directory on an idle server. **Quick and VPN runs transfer 18 MiB of test data** plus protocol overhead. CPU runs try to install missing sysbench from your configured repositories when permitted.

```sh
curl -fsSL https://chownyourlife.github.io/serverbench/ | bash
```

Use the VPN profile to test packet encryption, UDP, TCP, scheduling and public internet paths without disk or database workloads.

```sh
curl -fsSL https://chownyourlife.github.io/serverbench/ | bash -s vpn
```

For repeated local measurements or a longer run with a JSON report, pass the profile after `bash -s`.

```sh
curl -fsSL https://chownyourlife.github.io/serverbench/ | bash -s standard
curl -fsSL https://chownyourlife.github.io/serverbench/ | bash -s full --json run.json
```

To skip public tests and package installation, run `curl -fsSL https://chownyourlife.github.io/serverbench/ | bash -s quick --no-internet --no-install`. The launcher still downloads the benchmark itself.

The [Bash launcher](docs/serverbench.sh) needs curl, sha256sum and Python 3.8+. It downloads the [pinned benchmark](https://raw.githubusercontent.com/ChownYourLife/serverbench/1e2bae33cdbfa43307fe53da48a10938a2a59bec/serverbench.py), checks its SHA-256 digest and removes the temporary download on exit. The launcher URL tracks the current release. To inspect the pinned code first, use the download instructions below.

**The benchmarks generate real CPU load and disk writes.** Choose a maintenance window for production hosts.

### Profiles

| Profile | Local runs | Timed sample | Disk file | CPU worker cap | Download / upload per city | Total payload |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `quick` (Bash default) | 1 | 1 s | 64 MiB | 2 | 4 / 2 MiB | 18 MiB |
| `standard` (Python default) | 3 | 3 s | 256 MiB | 8 | 8 / 4 MiB | 36 MiB |
| `full` | 5 | 10 s | 1 GiB | All available | 16 / 4 MiB | 60 MiB |
| `vpn` | 2 | 2 s | None | — | 4 / 2 MiB | 18 MiB |

Automatic CPU workers respect process affinity and round a visible fractional cgroup CPU quota up to the next whole worker. Memory tests can use fewer workers on small machines. The script runs both single-threaded and parallel tests when multiple workers are available.

### Tools and privileges

The benchmark runs as a regular user. When the CPU suite is selected and sysbench is missing, ServerBench attempts to install it with apt-get, dnf, yum, apk, pacman or zypper. Only the package manager runs with elevated privileges, using root or non-interactive `sudo -n`. APT may refresh its package index. Installed packages and dependencies remain on the host. A failed installation leaves the built-in tests available. Use `--no-install` to skip this step entirely.

OpenSSL adds AES-256-GCM to CPU runs and is required for the VPN encryption score. Optional fio 3 adds four mixed disk tests. Only the private peer test needs iperf3. VPN mode skips the general CPU suite and sysbench setup.

### Download and inspect first

```sh
curl -fSsL https://raw.githubusercontent.com/ChownYourLife/serverbench/1e2bae33cdbfa43307fe53da48a10938a2a59bec/serverbench.py -o serverbench.py
echo '70c79522125946c85d9a656a8f7e827f07f4801ddc5f0bc0d48486208d444495  serverbench.py' | sha256sum -c -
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

# Run only the three public location tests
python3 -I serverbench.py --profile quick --only internet

# Test a VPN host and save a report
python3 -I serverbench.py -s vpn --json vpn.json
```

Use a new report filename. ServerBench creates owner-only reports and refuses to overwrite an existing file. Review system details, interface names, filesystem paths and peer addresses before sharing. The script never uploads reports.

## Public internet tests

The `internet` suite runs once per invocation, independent of `--seconds` and `--runs`. It contacts three Clouvider sites listed in the [LibreSpeed public directory](https://librespeed.org/backend-servers/servers.php). Each operator can see your source IP. The upload contains only generated random bytes. The table above excludes headers, probes, retransmissions, package downloads and any separately requested iperf3 traffic.

- **Speed** measures one real HTTPS download and upload per city in decimal Mbit/s. Timing excludes initial connection setup and includes the response. The benchmark checks the status and byte count. Short, single-connection tests can underestimate sustained capacity on fast or distant links.
- **Ping and jitter** use 20 ICMP echo requests spaced 200 ms apart. ServerBench tries the system ping utility if Linux denies access to ping sockets. Ping is the median round trip. Jitter is the mean absolute difference between consecutive successful round trips. With fewer than two replies, six HTTPS requests supply application-level latency and jitter instead. Each result names the method.
- **Packet loss** is the percentage of unanswered ICMP requests when at least one reply arrives. Resolution is five percentage points. If ICMP is unavailable or silent, the report shows `N/A` and excludes unknown loss from scoring. Filtering and rate limiting can affect ICMP independently of application traffic.
- **Path MTU and retransmits** come from [Linux TCP_INFO](https://github.com/torvalds/linux/blob/master/include/uapi/linux/tcp.h) on the HTTPS socket when available. They describe the kernel's current route estimate and TCP resend count. They do not measure a tunnel's inner MTU or UDP loss.

ServerBench records each location under `internet.locations` in JSON. A failed site is listed with its error. At least two successful locations are required for an internet score. Use `--no-internet` for local tests. An explicit `--only` list runs exactly those suites, so include `internet` if desired.

## VPN profile

The VPN profile measures the host and the routes in use. It never starts a tunnel, edits routes or reads VPN configuration. Public tests follow normal system routing. To compare a working VPN with a direct route, run the profile once on each route and check that traffic actually traverses the intended interface.

Local tests use 64-byte and 1,200-byte messages for ChaCha20-Poly1305 and connected UDP loopback echo. The UDP packet rate counts both datagrams in each round trip. Latency includes Python and kernel overhead. The profile also measures TCP echo, bulk loopback, sleep overshoot and interprocess pipe latency. These measurements do not directly establish the throughput of a specific tunnel protocol.

## Server rating

The terminal shows a bar and score for each category, then the weighted total out of 100. Bars are green from 75, yellow from 50 and red below 50. JSON saves the mode, formula version, inputs, weights and missing categories under `rating`. Compare runs with matching profiles, locations, probe methods, worker counts, durations and disk sizes. A score of 75 means performance at the reference level on average. These fixed targets are design choices, independent of any fleet percentile.

**Version 2** gives the internet 20% of the regular server score and 40% of the VPN score. The four internet reference values are 100 Mbit/s down, 50 Mbit/s up, 100 ms ping and 5 ms jitter. Each uses the median across successful cities. When available, mean ICMP loss across responding cities contributes a fifth, equally weighted metric. Its score starts at 100 and loses 10 points per percentage point of loss, with a floor of zero.

| Category | Server | VPN |
| --- | ---: | ---: |
| Internet | 20% | 40% |
| CPU | 24% | — |
| Memory | 12% | — |
| Disk | 20% | — |
| SQLite | 12% | — |
| Scheduler | 8% | 6% |
| TCP loopback | 4% | 12% |
| ChaCha20-Poly1305 | — | 24% |
| UDP loopback | — | 18% |

VPN encryption uses 500 MiB/s at 1,200 bytes as its reference. UDP uses 400,000 packets/s at 64 bytes, 350,000 packets/s at 1,200 bytes and 8 µs p99 at 1,200 bytes. With public testing disabled, local VPN weights are 40% crypto, 30% UDP, 20% TCP loopback and 10% scheduler.

**Local server scores** retain version 1. The reference values below also apply to these categories in version 2.

| Category | Weight | Reference values for 75 points |
| --- | ---: | --- |
| CPU | 30% | SHA-256 at 1,000 / 4,000 MiB/s and DEFLATE at 60 / 240 MiB/s, single / configured workers |
| Memory | 15% | Single-thread copy at 16,000 MiB/s and fill at 24,000 MiB/s |
| Disk | 25% | Sequential read at 1,000 MiB/s and write with flush at 750 MiB/s. 4 KiB QD1 random read at 12,000 IOPS and random write with fdatasync at 3,000 IOPS |
| SQLite | 15% | 250,000 indexed lookups/s and 3,000 commits/s |
| Scheduler | 10% | 200 µs p95 sleep overshoot and 10 µs p50 round trip between two processes |
| Loopback | 5% | 10 µs p50 TCP echo and 25 Gbit/s local TCP throughput |

For throughput, divide the measured median by its reference. For latency, divide the reference by the measured median. Score each ratio with `clamp(75 + 12.5 × log2(ratio), 0, 100)`. A twofold improvement earns 12.5 points before the cap. A zero throughput earns 0 and zero measured latency earns 100. Average the metrics within each category, round to one decimal, then take the weighted mean and round again. With a single worker, the same CPU measurement represents both single-thread speed and total tested capacity.

**Partial runs** show only complete categories. If a required category is missing, `rating.overall` is `null`. Buffered disk results are excluded because they may measure the page cache. Choose a filesystem supporting direct I/O for a complete server rating. Optional CPU tools, fio, multi-thread memory tests and private iperf3 measurements carry no weight.

## What the numbers mean

In an interactive terminal, the current workload and run number update in place. Each result puts its main measurement on the right, with numbers, units and run-to-run variation in aligned columns. Latency percentiles and operation counts appear dimmed on the line below. On narrow terminals, the test details move to that line too. Set `NO_COLOR=1` to disable ANSI styling and live updates. Redirected output is plain text, and `--json -` keeps the display on stderr.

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

The console shows the median of each metric across runs. Values from 100 up are whole numbers, and smaller values keep one or two decimals. The ± figure (+/- in plain text) is the CV of the main metric: the population standard deviation divided by the mean, as a percentage. It turns yellow at 10% or more, and such variation warrants another run on a quieter server. Percentiles are computed per sample before taking the median. JSON retains full precision, individual runs, minimums, maximums, CV, system inventory and before/after snapshots. Host CPU activity and load can include work outside the current container. Check throttling and CPU steal when comparing machines.

The header shows uptime, load averages, detected virtualization, swap, available CPU features, CPU frequency when exposed and the TCP congestion control algorithm. Containers can expose host-level information. CPU frequency is a snapshot.

A `NIC` line lists each network card's model, driver, firmware, link speed, MTU and queue count. It also marks the default route, half duplex and any state other than up. A virtual interface, such as a bridge or a container's veth, gets a line only when it carries the default route. Model names come from the pci.ids file that pciutils or hwdata installs. Without it, the line shows the PCI vendor and device IDs. Driver and firmware come from the kernel call behind `ethtool -i`, so ethtool need not be installed. Virtio and other virtual NICs often report no link speed, and the line then omits it. JSON lists every interface except loopback under `system.interfaces`, with the driver version, bus address and PCI ID, but no MAC or IP addresses.

### Storage limits

- Scratch files live in private temporary directories under `--disk-dir` (default current directory). Existing files and raw devices are never used as test targets. Known tmpfs and ramfs mounts are rejected. The free-space reserve is 5% of the filesystem, clamped to 128 MiB–2 GiB.
- Each sequential sample makes one complete pass over the configured size. Each 4 KiB QD1 random sample stops at the time limit, one file's worth of operations or 65,536 operations, whichever comes first. Per-write sync stops at 4,096 operations. SQLite caps each sample at 100,000 reads or 2,048 commits.
- Each optional fio sample stops at the file size or time limit. The three larger block sizes each have an additional 256 MiB transfer cap per sample. With small files, some large-block runs may be too short to reflect sustained performance.
- The file size controls space usage. Multiple write passes, SQLite journaling and filesystem behavior can make total writes much larger. Total run time depends on the number of workloads, repetitions and storage speed.
- ServerBench requests direct I/O and labels a buffered fallback when direct I/O is unavailable. Filesystem, hypervisor and controller caches may affect either mode. Compare equivalent mount types and I/O modes. Choose a larger file for fast storage.

## Optional private iperf3 tests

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

Use `--ip-version 4` or `--ip-version 6` to select the [iperf3 address family](https://software.es.net/iperf/invoking.html) for a peer. The default port is 5201. Use `--port` on the client and `-p` on the peer to change it. Stop the peer with Ctrl+C after testing. Use `--only network` without `--peer` for TCP loopback alone.

## Related benchmarks

The workload selection draws on the [YABS disk size sweep](https://github.com/masonr/yet-another-bench-script/blob/master/yabs.sh), [Bench.sh system inventory](https://github.com/teddysun/across/blob/master/bench.sh), [nench CPU and network checks](https://github.com/n-st/nench) and [UnixBench pipe tests](https://github.com/kdlucas/byte-unixbench). ServerBench uses its own timings, I/O mix and scoring formula. Compare results within the same benchmark and version.

## Verification

Run `python3 -m unittest -v` from a writable, disk-backed checkout on Linux. Tests use a temporary 16 MiB file and local TCP. No external peer is needed.

Exit status is 0 for success, 1 for a failed suite or report I/O error, 2 for invalid arguments and 130 for an interrupted run. A failed suite leaves other suites enabled. Missing optional fio is reported as a skip.

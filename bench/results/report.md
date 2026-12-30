# nanio vs Tokio

Workloads 30 · Workers 1, 4 · Rounds per group 18 · 2,304 main process samples

[Raw trials](rounds.csv) · [Summary](summary.csv) · [Environment and source hashes](environment.json)

- Intel(R) Core(TM) Ultra 7 265 · Linux 7.3.9 · btrfs · powersave governor
- Tokio 1.55.0 · rustc 1.100.1 (20ddd0171 2026-11-25) · Working tree based on `22980fafd82e`
- Runtime CPUs `[2, 3, 4, 5, 6, 7]` · TCP client CPUs `[8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]`
- Measurement started 2026-12-30T17:00:29+00:00 · source SHA-256 `9ac432293bf5b9dcd95cd8520c000f83a531a670f105b70440d3b675f15fcef3`

These measurements describe one host. File reads use a warm page cache and TCP runs over loopback. Worker counts exclude the calling thread and any auxiliary threads.

## Throughput

Higher is better. Absolute rates are medians. Each ratio is the median of nanio ÷ standard Tokio within the same round, followed by its first and third quartiles. M means million. TCP counts complete round trips or request bytes only.

![Throughput ratios and interquartile ranges](throughput.svg)

| Workload | Workers | Unit | nanio | Tokio | Ratio [Q1, Q3] |
|---|---:|---|---:|---:|---:|
| Spawn in batches | 1 | ops/s | 5.194 M | 2.823 M | 1.837 [1.667, 1.885] |
| Spawn in batches | 4 | ops/s | 3.672 M | 3.020 M | 1.208 [1.199, 1.231] |
| Spawn then await | 1 | ops/s | 5.874 M | 6.797 M | 0.863 [0.849, 0.880] |
| Spawn then await | 4 | ops/s | 5.819 M | 4.155 M | 1.398 [1.371, 1.403] |
| Spawn then await (long) | 1 | ops/s | 6.008 M | 7.140 M | 0.841 [0.839, 0.843] |
| Spawn then await (long) | 4 | ops/s | 5.984 M | 4.173 M | 1.434 [1.427, 1.439] |
| Yield | 1 | ops/s | 61.348 M | 24.196 M | 2.531 [2.514, 2.546] |
| Yield | 4 | ops/s | 197.589 M | 45.638 M | 4.356 [4.216, 4.464] |
| Select + cancel timer | 1 | ops/s | 13.435 M | 5.626 M | 2.385 [2.362, 2.408] |
| Select + cancel timer | 4 | ops/s | 33.230 M | 2.171 M | 15.406 [12.781, 16.241] |
| Join + yield | 1 | ops/s | 47.259 M | 14.566 M | 3.257 [3.113, 3.535] |
| Join + yield | 4 | ops/s | 74.237 M | 13.814 M | 5.301 [5.243, 5.722] |
| Yield with timeout | 1 | ops/s | 11.078 M | 7.033 M | 1.568 [1.552, 1.602] |
| Yield with timeout | 4 | ops/s | 24.283 M | 1.716 M | 14.125 [13.754, 14.668] |
| Mutex | 1 | ops/s | 43.076 M | 37.874 M | 1.137 [1.131, 1.146] |
| Mutex | 4 | ops/s | 12.250 M | 6.709 M | 1.826 [1.812, 1.849] |
| RwLock (7 reads / 1 write) | 1 | ops/s | 19.842 M | 14.169 M | 1.403 [1.390, 1.418] |
| RwLock (7 reads / 1 write) | 4 | ops/s | 10.193 M | 7.032 M | 1.445 [1.422, 1.470] |
| Semaphore (1–4 permits) | 1 | ops/s | 10.947 M | 10.025 M | 1.096 [1.070, 1.106] |
| Semaphore (1–4 permits) | 4 | ops/s | 10.990 M | 6.082 M | 1.825 [1.765, 1.866] |
| Notify round trip | 1 | ops/s | 5.156 M | 7.874 M | 0.653 [0.647, 0.667] |
| Notify round trip | 4 | ops/s | 4.953 M | 4.768 M | 1.039 [0.994, 1.056] |
| MPSC send | 1 | ops/s | 34.242 M | 18.068 M | 1.898 [1.889, 1.905] |
| MPSC send | 4 | ops/s | 33.843 M | 6.175 M | 5.446 [5.326, 5.585] |
| MPSC reserve + send | 1 | ops/s | 22.640 M | 18.560 M | 1.225 [1.216, 1.234] |
| MPSC reserve + send | 4 | ops/s | 22.573 M | 6.301 M | 3.595 [3.546, 3.658] |
| MPSC + 256 steps + I/O | 1 | ops/s | 8.622 M | 6.058 M | 1.419 [1.414, 1.434] |
| MPSC + 256 steps + I/O | 4 | ops/s | 8.519 M | 6.986 M | 1.211 [1.200, 1.237] |
| MPSC + 4,096 steps + I/O | 1 | ops/s | 612,618 | 442,741 | 1.383 [1.378, 1.392] |
| MPSC + 4,096 steps + I/O | 4 | ops/s | 1.273 M | 1.547 M | 0.822 [0.732, 0.999] |
| Oneshot | 1 | ops/s | 26.255 M | 31.277 M | 0.841 [0.826, 0.868] |
| Oneshot | 4 | ops/s | 96.269 M | 50.312 M | 1.860 [1.663, 2.159] |
| MPSC round trip | 1 | ops/s | 6.700 M | 5.645 M | 1.190 [1.171, 1.195] |
| MPSC round trip | 4 | ops/s | 6.471 M | 3.495 M | 1.861 [1.847, 1.879] |
| Read 4 KiB | 1 | MiB/s | 7,351.5 | 1,097.2 | 6.740 [6.595, 6.915] |
| Read 4 KiB | 4 | MiB/s | 7,203.2 | 915.8 | 7.780 [7.705, 7.915] |
| Read 64 KiB | 1 | MiB/s | 13,335 | 5,049.6 | 2.636 [2.613, 2.685] |
| Read 64 KiB | 4 | MiB/s | 13,170 | 4,724.2 | 2.787 [2.745, 2.825] |
| Read 64 KiB × 8 | 1 | MiB/s | 19,424 | 16,659 | 1.159 [1.149, 1.198] |
| Read 64 KiB × 8 | 4 | MiB/s | 59,335 | 20,966 | 2.839 [2.788, 2.882] |
| Read 128 KiB × 16 | 1 | MiB/s | 19,361 | 24,344 | 0.793 [0.773, 0.835] |
| Read 128 KiB × 16 | 4 | MiB/s | 54,887 | 36,090 | 1.541 [1.456, 1.608] |
| Write 64 KiB + sync | 1 | MiB/s | 1,980.0 | 1,972.4 | 0.986 [0.889, 1.285] |
| Write 64 KiB + sync | 4 | MiB/s | 2,076.3 | 2,047.5 | 1.016 [0.856, 1.209] |
| TCP 64 B × 1 | 1 | req/s | 145,698 | 152,067 | 0.942 [0.926, 0.964] |
| TCP 64 B × 1 | 4 | req/s | 146,244 | 151,490 | 0.966 [0.929, 0.991] |
| TCP 64 B × 16 | 1 | req/s | 398,199 | 419,985 | 0.951 [0.938, 0.959] |
| TCP 64 B × 16 | 4 | req/s | 1.166 M | 1.022 M | 1.138 [1.121, 1.160] |
| TCP 4 KiB × 32 | 1 | MiB/s | 1,312.9 | 1,360.4 | 0.951 [0.937, 0.976] |
| TCP 4 KiB × 32 | 4 | MiB/s | 4,061.7 | 3,399.2 | 1.184 [1.163, 1.222] |
| TCP 64 KiB × 8 | 1 | MiB/s | 6,360.7 | 6,246.6 | 1.026 [1.001, 1.045] |
| TCP 64 KiB × 8 | 4 | MiB/s | 15,190 | 13,425 | 1.149 [1.098, 1.220] |

### Warm page cache

Median MiB/s. The third build enables the experimental io_uring backend in the same Tokio release. A separate syscall trace checks all three read paths before timing.

| Workload | Workers | nanio | Standard Tokio | Tokio ring |
|---|---:|---:|---:|---:|
| Read 4 KiB | 1 | 7,351.5 | 1,097.2 | 3,525.4 |
| Read 4 KiB | 4 | 7,203.2 | 915.8 | 3,487.1 |
| Read 64 KiB | 1 | 13,335 | 5,049.6 | 11,958 |
| Read 64 KiB | 4 | 13,170 | 4,724.2 | 11,849 |
| Read 64 KiB × 8 | 1 | 19,424 | 16,659 | 19,778 |
| Read 64 KiB × 8 | 4 | 59,335 | 20,966 | 14,815 |
| Read 128 KiB × 16 | 1 | 19,361 | 24,344 | 15,530 |
| Read 128 KiB × 16 | 4 | 54,887 | 36,090 | 22,991 |

## Latency

Microseconds, lower is better. Each cell shows the median of per-round nearest-rank percentiles. Sleep durations include the requested millisecond. TCP times cover one loopback round trip.

![P99 latency in microseconds](latency.svg)

| Workload | Workers | nanio P50 | Tokio P50 | nanio P95 | Tokio P95 | nanio P99 | Tokio P99 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Sleep 1 ms | 1 | 1,006.44 | 2,146.74 | 1,007.22 | 2,193.33 | 1,009.92 | 2,254.74 |
| Sleep 1 ms | 4 | 1,006.42 | 2,145.72 | 1,007.18 | 2,193.48 | 1,014.74 | 2,257.85 |
| Sleep 1 ms × 64 | 1 | 1,008.03 | 2,178.31 | 1,013.61 | 2,293.85 | 1,016.05 | 2,351.38 |
| Sleep 1 ms × 64 | 4 | 1,007.83 | 2,181.05 | 1,011.95 | 2,305.40 | 1,017.28 | 2,374.39 |
| TCP 64 B × 1 | 1 | 6.48 | 6.14 | 7.81 | 7.53 | 8.09 | 7.91 |
| TCP 64 B × 1 | 4 | 6.39 | 6.14 | 7.77 | 7.50 | 8.07 | 7.86 |
| TCP 64 B × 16 | 1 | 39.45 | 39.94 | 43.18 | 44.12 | 45.61 | 46.63 |
| TCP 64 B × 16 | 4 | 13.13 | 15.00 | 16.62 | 20.77 | 19.41 | 23.88 |
| TCP 4 KiB × 32 | 1 | 94.17 | 93.15 | 102.42 | 101.69 | 109.28 | 107.62 |
| TCP 4 KiB × 32 | 4 | 26.74 | 35.35 | 39.02 | 53.02 | 43.84 | 62.51 |
| TCP 64 KiB × 8 | 1 | 74.92 | 84.28 | 89.35 | 98.79 | 100.19 | 115.46 |
| TCP 64 KiB × 8 | 4 | 26.45 | 30.38 | 31.01 | 38.88 | 42.89 | 49.92 |

Across both runtimes, 0 of 608,256 measured sleeps returned early.

## Memory

Tasks wait on a semaphore with zero permits. The main thread holds every handle. The median RSS increase per task includes waiters, handles, allocator overhead and any space reserved for the eventual output. No output has been returned at sampling time.

![Incremental resident bytes per task](memory.svg)

| Workload | Tasks | Workers | Runtime | Threads | Idle MiB | Parked MiB | B/task |
|---|---:|---:|---|---:|---:|---:|---:|
| Parked, empty output | 50,000 | 1 | nanio | 2 | 2.23 | 18.15 | 334.40 |
| Parked, empty output | 50,000 | 1 | Tokio | 2 | 2.77 | 21.75 | 397.68 |
| Parked, empty output | 50,000 | 4 | nanio | 5 | 2.29 | 19.52 | 361.27 |
| Parked, empty output | 50,000 | 4 | Tokio | 5 | 2.85 | 21.81 | 398.09 |
| Parked, 4 KiB output | 8,192 | 1 | nanio | 2 | 2.23 | 5.17 | 375.50 |
| Parked, 4 KiB output | 8,192 | 1 | Tokio | 2 | 2.81 | 37.13 | 4394.00 |
| Parked, 4 KiB output | 8,192 | 4 | nanio | 5 | 2.29 | 5.49 | 410.75 |
| Parked, 4 KiB output | 8,192 | 4 | Tokio | 5 | 2.89 | 37.21 | 4393.25 |

## CPU cost

Each cell is the median of 6 separate runs. Process CPU time includes startup, warmup and teardown. Counts include warmup operations. Cores equal total CPU time divided by wall time. Switches count voluntary context switches per 1,000 operations. [CPU samples](cpu.csv)

![CPU nanoseconds per operation](cpu.svg)

| Workload | Workers | nanio ns/op | Tokio ns/op | nanio switches | Tokio switches | nanio cores | Tokio cores |
|---|---:|---:|---:|---:|---:|---:|---:|
| Spawn in batches | 1 | 358.31 | 658.00 | 16.40 | 17.09 | 1.67 | 1.71 |
| Spawn in batches | 4 | 573.84 | 850.61 | 53.68 | 113.71 | 2.01 | 2.49 |
| Spawn then await | 1 | 251.89 | 217.43 | 0.19 | 0.16 | 0.94 | 0.92 |
| Spawn then await | 4 | 276.58 | 446.10 | 0.43 | 122.92 | 1.00 | 1.36 |
| Spawn then await (long) | 1 | 173.76 | 146.77 | 0.01 | 0.01 | 0.99 | 0.99 |
| Spawn then await (long) | 4 | 175.86 | 382.96 | 0.03 | 87.48 | 1.00 | 1.56 |
| Yield | 1 | 21.98 | 46.76 | 0.01 | 0.02 | 0.96 | 0.98 |
| Yield | 4 | 26.41 | 94.16 | 0.05 | 0.06 | 2.34 | 3.36 |
| Mutex | 1 | 29.48 | 32.18 | 0.01 | 0.02 | 0.98 | 0.98 |
| Mutex | 4 | 89.68 | 244.22 | 0.05 | 53.91 | 1.00 | 1.59 |
| MPSC send | 1 | 40.30 | 64.68 | 0.02 | 0.03 | 0.96 | 0.97 |
| MPSC send | 4 | 43.82 | 569.01 | 0.10 | 36.55 | 1.01 | 3.29 |
| MPSC reserve + send | 1 | 54.42 | 64.11 | 0.02 | 0.03 | 0.97 | 0.97 |
| MPSC reserve + send | 4 | 59.67 | 569.97 | 0.10 | 34.74 | 1.00 | 3.31 |
| MPSC + 256 steps + I/O | 1 | 155.98 | 211.41 | 0.08 | 0.14 | 0.95 | 0.96 |
| MPSC + 256 steps + I/O | 4 | 191.23 | 538.21 | 0.56 | 31.05 | 1.05 | 2.75 |
| MPSC + 4,096 steps + I/O | 1 | 2,023.76 | 2,648.98 | 0.98 | 0.87 | 0.98 | 0.97 |
| MPSC + 4,096 steps + I/O | 4 | 2,239.69 | 2,887.15 | 20.89 | 33.47 | 1.76 | 2.70 |
| RwLock (7 reads / 1 write) | 1 | 93.52 | 107.81 | 0.13 | 0.09 | 0.93 | 0.94 |
| RwLock (7 reads / 1 write) | 4 | 151.25 | 321.83 | 0.42 | 78.46 | 1.02 | 1.71 |
| Semaphore (1–4 permits) | 1 | 135.38 | 134.87 | 0.08 | 0.09 | 0.94 | 0.94 |
| Semaphore (1–4 permits) | 4 | 141.92 | 309.41 | 0.39 | 86.36 | 1.02 | 1.45 |
| Oneshot | 1 | 53.97 | 48.54 | 0.04 | 0.06 | 0.95 | 0.95 |
| Oneshot | 4 | 64.29 | 98.77 | 0.20 | 0.56 | 1.91 | 2.24 |
| Select + cancel timer | 1 | 124.14 | 214.80 | 0.27 | 0.26 | 0.98 | 0.97 |
| Select + cancel timer | 4 | 177.10 | 1,582.90 | 0.48 | 266.45 | 1.98 | 3.13 |
| Join + yield | 1 | 69.02 | 108.12 | 0.09 | 0.09 | 0.93 | 0.93 |
| Join + yield | 4 | 92.43 | 323.38 | 0.35 | 0.79 | 1.73 | 2.73 |
| Yield with timeout | 1 | 122.57 | 182.23 | 0.08 | 0.11 | 0.95 | 0.96 |
| Yield with timeout | 4 | 200.85 | 2,022.44 | 0.52 | 276.08 | 2.12 | 3.27 |
| MPSC round trip | 1 | 224.30 | 247.99 | 0.18 | 0.16 | 0.94 | 0.93 |
| MPSC round trip | 4 | 263.45 | 517.33 | 0.58 | 133.03 | 1.02 | 1.36 |
| Notify round trip | 1 | 290.74 | 203.52 | 0.19 | 0.18 | 0.95 | 0.93 |
| Notify round trip | 4 | 300.89 | 412.42 | 0.53 | 101.73 | 1.00 | 1.37 |
| Sleep 1 ms | 1 | 32,801.47 | 35,154.41 | 2,011.03 | 1,031.25 | 0.03 | 0.02 |
| Sleep 1 ms | 4 | 40,485.29 | 37,992.65 | 2,036.76 | 1,082.72 | 0.04 | 0.02 |
| Sleep 1 ms × 64 | 1 | 1,385.15 | 1,559.68 | 35.81 | 17.74 | 0.08 | 0.04 |
| Sleep 1 ms × 64 | 4 | 2,800.78 | 1,897.84 | 136.50 | 36.68 | 0.17 | 0.05 |

## CPU affinity

A single task reads 64 KiB blocks with four workers. Each CPU set width gets 18 rounds with rotating CPU IDs. Rates are median MiB/s [Q1, Q3]. Switches are voluntary, per process, including warmup. [Affinity samples](affinity.csv)

| CPUs | nanio | Tokio | Tokio ring | nanio switches | Tokio switches | Ring switches |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 13,414 [13,129, 13,537] | 8,382 [8,347, 8,537] | 11,947 [11,795, 12,046] | 10 | 12,682 | 54 |
| 2 | 13,328 [13,237, 13,504] | 4,841 [4,785, 4,929] | 11,811 [11,590, 11,970] | 12 | 13,845 | 20 |
| 3 | 13,277 [13,097, 13,411] | 4,770 [4,743, 4,810] | 11,858 [11,643, 12,040] | 12 | 13,856 | 22 |
| 4 | 13,065 [12,980, 13,425] | 4,814 [4,757, 4,855] | 11,855 [11,793, 11,970] | 14 | 13,850 | 21 |
| 5 | 13,194 [12,924, 13,346] | 4,694 [4,664, 4,757] | 11,802 [11,682, 11,924] | 16 | 13,849 | 21 |
| 6 | 13,077 [12,982, 13,176] | 4,774 [4,717, 4,809] | 12,014 [11,840, 12,146] | 14 | 13,847 | 20 |

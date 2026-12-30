# Benchmarking nanio against Tokio

[Full report](results/report.md) · [Throughput](results/throughput.svg) · [P99 latency](results/latency.svg) · [CPU cost](results/cpu.svg) · [Memory](results/memory.svg)

The suite runs the same workloads with native nanio and Tokio's multithreaded runtime. The main comparison uses standard Tokio 1.55.0. A third build enables Tokio's experimental io_uring backend for file reads. The [Rattle](main.rt) and [Rust](tokio/src/main.rs) programs share the same process protocol, input data and [TCP client](tokio/src/bin/client.rs).

## Reproduce the measurements

Start in the repository root with the [nanio toolchain](../README.md#quick-start). Add Python 3.10+, a Rust 2024 toolchain, Cargo, `taskset` and `strace`. The runner needs two disjoint CPU sets, access to `/proc` and permission to trace child processes and use io_uring. The scripts can obtain Rust and strace through Guix. Cargo needs the packages in [Cargo.lock](tokio/Cargo.lock) cached or available for download.

```sh
make bench
```

Results go to `build/bench/results/`. Keep the machine idle and use a separate output directory for each experiment. The following commands rebuild the executables, run a smaller experiment and regenerate the published report independently.

```sh
make bench-build
make bench-run BENCH_ROUNDS=6 BENCH_CPU_ROUNDS=2 BENCH_OUT=build/bench/selected \
  BENCH_ARGS="--workers 1 4 --cases mpsc reserve notify read64k sleep64 tcp4k_x32 parked"
make bench-report BENCH_OUT=bench/results
make bench-check
```

`bench-report` and `bench-check` only need Python. To override CPU placement, pass both `--server-cpus 2-7` and `--client-cpus 8-19` in `BENCH_ARGS`, adjusted for your host. Set `--seed` to change the workload order and input data. Use a multiple of six main rounds to balance all execution orders, including the three-way read comparison.

## What was measured

The [published run](results/environment.json) used an Intel Core Ultra 7 265, Linux 7.3.9 and Btrfs. Runtime processes ran on CPUs 2–7 and the client on 8–19. Each of 30 workloads ran with one and four workers for 18 rounds. The 2,304 main samples include four three-way read comparisons. The runner also collected 456 CPU samples in six rounds and 324 samples in a separate CPU affinity experiment.

The snapshot records the working tree based on `22980fafd82e` with changes present. Its source hash identifies the measured code. The record also includes hashes of the Rattle workloads, measurement scripts and executables. [Build checks](build.sh) cover the final Rattle verdict and reviewed external assumptions. The runner rejects changed inputs or binaries before timing. Rattle uses `-O3 --whole-program`. Rust uses the locked release profile with fat LTO and `x86-64-v3`.

### Workloads

Each timed process creates its runtime before measuring. Most workloads run a smaller warmup in that same process. The [case definitions](run.py) give exact counts, including warmups. The two memory cases take snapshots instead of timing work.

| Cases | Operation and checks |
| --- | --- |
| `spawn` | Spawn 4,096 tasks, await every result and repeat 64 times. Verify the sum. |
| `chain`, `chain_long` | A worker spawns and awaits one child at a time, for 32,768 or 524,288 children. |
| `yield` | 128 tasks yield 4,096 times each. |
| `mutex` | 32 tasks each increment a counter 16,384 times, yielding outside the lock every 64 updates. |
| `rwlock` | Eight tasks each perform 8,192 operations, one write followed by seven reads. Check monotonic reads and the final count. |
| `semaphore` | Eight tasks request one to four of four permits, 8,192 times per task. Yield while holding permits every 32 iterations. Verify all permits return. |
| `mpsc`, `reserve` | Four producers each send 65,536 integers through a capacity-64 channel to one consumer. Compare direct sends with reserving a slot first. Check message count and sum. |
| `mpsc_work`, `mpsc_heavy` | Four producers each send 16,384 or 2,048 messages while racing an idle TCP accept. Compute 256 or 4,096 dependent rotate-and-add steps per message. Verify against a separate Python calculation. |
| `oneshot` | Eight tasks each create 16,384 channels, send and receive within the same task and verify the value. |
| `pingpong`, `notify` | Two tasks complete 32,768 round trips over two capacity-one channels or two notification objects. Check sequence numbers for channels and completed exchanges for notifications. |
| `select`, `join`, `timeout` | Eight tasks perform 8,192 operations each. Poll a 60 s timer first and cancel it with a ready branch, join a yield with a ready branch, or wrap a yield in a 60 s timeout. Both programs use left priority for the timer race. |
| `read4k`, `read64k` | A task opens and sequentially reads 128 or 256 MiB. Verify exact reads and the sum of each block's first and last bytes. |
| `read64k_x8`, `read128k_x16` | Each task opens the same input independently and starts at byte zero. Eight readers process 1 GiB in total, or 16 readers process 512 MiB. |
| `write64k` | Create or truncate a file, write 512 copies of a seeded 64 KiB block and call `sync_data` once at the end. Tokio flushes first. Compare all 32 MiB after timing. |
| `sleep1`, `sleep64` | Time 256 sleeps in one task or 128 sleeps each in 64 tasks, from requesting 1 ms to resumption. Record every early return. |
| `tcp64`, `tcp64_x16` | Echo 64 B over one connection for 16,384 requests or over 16 connections for 4,096 requests each. |
| `tcp4k_x32`, `tcp64k_x8` | Echo 4 KiB over 32 connections for 1,024 requests each, or 64 KiB over eight connections for 2,048 requests each. |
| `parked`, `parked4k` | Hold handles for 50,000 tasks with empty output or 8,192 tasks returning 4 KiB arrays. Park them on a semaphore with zero permits, then close it and verify all returned values. |

The [Rattle](mixed.rt) and [Rust](tokio/src/mixed.rs) mixed workloads exercise scheduling while an I/O request is pending. Comparing language implementations includes differences in compiler output, task representation, synchronization and drivers.

## Reading the results

- **Pairing.** The runner shuffles case and worker groups and cycles through randomized permutations of engine order per group. It starts a fresh process for every [trial](results/rounds.csv) with logging disabled. For each pair it divides nanio throughput by standard Tokio throughput, then takes the median and inclusive quartiles. Dividing the two absolute medians may give a different number. The whiskers show spread across trials.
- **Files.** The runner touches each input page before reading. Reported MiB/s measures logical throughput from the warm page cache. Physical storage performance requires a separate experiment. nanio uses explicit offsets and Tokio uses independent cursors. The `tokio-ring` build enables `tokio/io-uring` and `--cfg tokio_unstable`. Before timing, strace observed 36 regular input reads for standard Tokio, and 38 `io_uring_enter` calls with zero regular input reads for each ring build. The timed runs execute without tracing.
- **Network.** Each IPv4 loopback connection uses a separate blocking client thread and one outstanding request. Both endpoints enable `TCP_NODELAY`. After warmup the clients synchronize at a barrier. Each request includes a sequence number and every echo is checked byte for byte. Elapsed time spans the earliest start to the latest finish. MiB/s counts request bytes only.
- **Latency.** The [summary](results/summary.csv) reports the median of each round's nearest-rank P50, P95 and P99. TCP measures send to full reply. Timer latency includes the requested sleep. The latency, CPU and memory charts scale each row independently.
- **Memory.** After 50 ms at each checkpoint, the runner samples `smaps_rollup`. The RSS delta includes tasks, handles, wait queues and allocator overhead. nanio allocates output storage on completion. The parked-task cases exclude completed results held by callers.
- **CPU.** [Separate processes](results/cpu.csv) measure `RUSAGE_CHILDREN` over creation, warmup, execution and teardown. Operation counts include warmups. Effective cores equal user plus system CPU time divided by wall time. A higher value can reflect useful work, contention or spinning. [Affinity trials](results/affinity.csv) hold the worker count at four and rotate CPU IDs at each allowed width for a single 64 KiB sequential reader.

Work can migrate between workers. A four-worker run can use additional threads for the caller, I/O or blocking operations. These results apply to this host, cache state and concurrency pattern.

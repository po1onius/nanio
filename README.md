<p align="center">
  <img src="docs/assets/nanio.png" alt="nanio logo" width="160" height="160">
</p>

<h1 align="center">nanio</h1>

<p align="center"><strong>An async runtime for Rattle on Linux, built around io_uring.</strong></p>

<p align="center">
  <a href="https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56"><img alt="Rattle 3237c14" src="https://img.shields.io/badge/Rattle-3237c14-5447ad"></a>
  <a href="#quick-start"><img alt="Linux x86-64-v3" src="https://img.shields.io/badge/Linux-x86--64--v3-263750"></a>
  <a href="docs/runtime.md"><img alt="I/O via io_uring" src="https://img.shields.io/badge/I%2FO-io__uring-007769"></a>
</p>

<p align="center">
  English · <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="docs/api.md">API guide</a> ·
  <a href="examples/echo.rt">TCP example</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="docs/proof-architecture.md">Proofs</a>
</p>

nanio runs async tasks, timers, TCP connections and file operations in Rattle. You can borrow local data in the root future, spawn work across threads and carry a child task's result contract back to its caller.

- **Task ownership.** Dropping a live handle requests cancellation. Use `detach()` to let a task continue in the background.
- **Cooperative scheduling.** Workers share work through local queues and work stealing. Each can open its own io_uring on demand, with a shared ring for the root task and fallback.
- **Backpressure.** Bounded channels let you reserve capacity before handing over a message. Locks, semaphores and notifications handle cancelled waiters.
- **Checked contracts.** Rattle checks properties of polling, cancellation, result delivery and resource ownership. The [proof guide](docs/proof-architecture.md) shows what an application can rely on.

## Quick start

Use an x86-64-v3 CPU and Linux with io_uring enabled and `IORING_FEAT_NODROP` available. Linux 6.1 or newer is recommended. The test suite uses IPv4 and IPv6 loopback. Container filters can block io_uring setup.

Install [Bazelisk](https://github.com/bazelbuild/bazelisk) as `bazel` or use Bazel 9.3.1. You also need a C toolchain and the liburing development files (tested with 2.15).

Check out [Rattle 3237c14](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56) beside nanio and follow [Rattle's bootstrap instructions](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/README.md#building-from-source). Keep the whole checkout, including `antt/` and `x86-model/`. The [Bazel module](MODULE.bazel) expects the compiler at `../rattle/rattle/build/rattle`.

From the nanio root, build both examples and run the scheduler check.

```sh
bazel build //examples:basic //examples:echo
bazel run //examples:basic
```

For a different checkout, pass `--override_module=rattle=/path/to/rattle/rattle` after `build` or `run`. The first build downloads Bazel dependencies, including the Rust toolchain for the C bridge, and verifies Rattle's standard library. Both examples check the [reviewed C declarations](ffi/assumptions.txt).

The [example](examples/basic.rt) starts two workers and exits with status 0 when the child returns 42. Set `NANIO_LOG=1` to see scheduling and I/O events on stderr.

```rattle
use nanio::{Result, Runtime};
use nanio::task::{spawn, yield_now};
use nanio::time::{Duration, sleep};

#[partial]
async fn work() -> Result<u8> {
    yield_now().await;
    sleep(Duration::from_millis(10)).await?;
    Ok(42)
}
```

The root task awaits the child. `job.await?` checks delivery and returns the child's own `Result`. `Runtime::run` flattens the root and runtime errors.

```rattle
let result = Runtime::new(2).and_then(|rt| {
    rt.run(async {
        let job = spawn(work())?;
        job.await?
    })
});
```

For a network example, run `NANIO_CLIENTS=4 bazel run //examples:echo`. The [server](examples/echo.rt) prints its loopback address, accepts four connections and applies a 30-second timeout to each read.

> [!IMPORTANT]
> Native tasks use `task::Signal`. Their `Context` has a no-op waker. Futures that depend on `cx.waker()` need [`nanio::compat`](docs/api.md#wakers) and the `std` build profile.

## Benchmarks

[30 workloads](bench/README.md) · [Full report](bench/results/report.md) · [P99 latency](bench/results/latency.svg) · [CPU cost](bench/results/cpu.svg) · [Memory](bench/results/memory.svg) · [Raw trials](bench/results/rounds.csv)

On an Intel Core Ultra 7 265 running Linux 7.3.9, we paired nanio with standard Tokio 1.55.0 for 18 rounds at each worker count. With four workers, nanio reached **5.45×** Tokio's bounded MPSC throughput and **1.18×** its 32-connection 4 KiB echo throughput. It reached **0.97×** on a single 64 B connection and **0.82×** on the compute-heavy channel workload.

![Throughput relative to Tokio with one and four workers. Dots show the paired median and whiskers show the interquartile range.](bench/results/throughput.svg)

Each ratio compares the two runtimes within a round. Values above 1× favor nanio. Reads use a warm page cache and TCP uses loopback. The [file results](bench/results/report.md#warm-page-cache) also include Tokio's experimental io_uring backend. Use `make bench` to measure your own machine.

## Development

The [Make targets](Makefile) use the standalone Rattle compiler and precompiled standard library. See [building an application](docs/api.md#building-an-application) for the required paths and tools.

| Command | Purpose |
| --- | --- |
| `make` | Build and verify the library |
| `make check` | Verify and run native, standard-waker, interoperability and fault-injection tests |
| `make proof-check` | Check that targeted invalid programs and proof mutations are rejected |
| `make dev` / `make release` | Run the suite with a fast unproved build or an optimized verified build |
| `make stress` / `make sanitize` | Run 100 stress rounds or check the C layer with ASan and UBSan |
| `make bench-check` | Rebuild and validate the published report with Python 3.10+ |

## Documentation

- [API guide](docs/api.md) covers tasks, timeouts, channels, TCP and files.
- [Migration guide](docs/migration.md) lists removed interfaces and behavior changes.
- [Runtime design](docs/runtime.md) explains scheduling, cancellation and kernel buffer lifetimes.
- [Proof architecture](docs/proof-architecture.md) connects application contracts to the implementation.
- [Benchmark methodology](bench/README.md) specifies workloads, CPU placement and reproduction commands.

Rattle checks contracts at the MIR level. The build compares 17 external C declarations against [reviewed assumptions](ffi/assumptions.txt). The C layer, liburing, kernel and compiler backend remain trusted. The proofs do not establish global liveness or freedom from deadlock. See the [verification boundary](docs/proof-architecture.md#verification-boundary) and [Rattle attribution](docs/licenses/Rattle.md).

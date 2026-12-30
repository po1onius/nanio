# nanio API guide

[Quick start](../README.md#quick-start) · [Examples](../examples) · [Migration](migration.md) · [Runtime design](runtime.md)

## Starting a runtime

`Runtime::new(n)` starts n native workers with a default ring depth of 256. To set the ring depth and the maximum number of standard-waker threads, use a builder.

```rattle
let rt = Runtime::builder(4).ring_depth(128).compat_workers(2).build()?;
```

Both worker counts range from 1 to 256. Ring depth ranges from 2 to 32,768 and the kernel may round up. Depth limits the submission queue of each ring. More operations can be waiting at once. A runtime with n workers can open up to n + 1 rings.

| Entry point | Use it for | Result |
| --- | --- | --- |
| `rt.run(f)` | A root future returning `nanio::Result<T>` | `Result<T>` with both error layers combined |
| `rt.block_on(f)` | Any eligible native future, including one whose errors you want to keep separate | `Result<F::Output>` |
| `compat::block_on(&rt, f)` | A root future requiring a standard waker | `Result<F::Output>` |

The root runs on the calling thread and may borrow local data or use non-`Send` state. Calling any of these blocking entry points inside a task returns `Error::BlockingInRuntime`.

Use `Runtime::spawn`, `Handle::spawn` or `task::spawn` to schedule a native child. Both the future and its output must be `Send + 'static`. Obtain a handle with `rt.handle()`, pass it between threads or call `Handle::current()?` inside a task. Submission after shutdown returns `Error::Closed`.

All three native entry points provide `spawn_tracked`. Its `task::TrackedJoinHandle<F>` keeps the child future's result contract available to the caller. Ordinary `task::JoinHandle<T>` keeps only the output type, so handles from different futures can share a collection. See the [contract tests](../tests/contracts.rt).

## Task ownership and cancellation

**Dropping a live handle requests cancellation.** Use `job.detach()` to release ownership and continue in the background. Cancellation is cooperative. A poll already in progress may still succeed. The runtime drops the task future before notifying its waiter.

| Operation | Behavior |
| --- | --- |
| `job.await` | Consumes the handle. Returns `Error::Cancelled` on cancellation. |
| `job.try_join()` | Borrows a mutable handle. Returns `Error::WouldBlock` if pending. |
| `job.blocking_join()` | Borrows a mutable handle. Inside a task, returns `Error::BlockingInRuntime` and leaves the result available. |
| `timeout(d, &mut job).await` | On timeout you can still wait, abort or detach. |
| `timeout(d, job).await` | On timeout the owned handle drops and requests cancellation. The call can return before cleanup finishes. |
| `job.abort()` | Indicates whether the request was accepted. Read the result for the final outcome. |
| `job.abort_and_wait().await?` | Borrows a mutable handle. Yields `None` for cancellation or `Some(value)` if completion won. |

A handle delivers one result. Trying to take it again returns `Error::Consumed`. For a child returning `nanio::Result<T>`, the outer result of `job.await` describes task delivery. `job.await?` yields the child's own result. Use `let value = job.await.flatten()?;` to extract the value when both layers have the same error type.

## Combining tasks

- `task::join(a, b)` drives two futures in one task and returns their outputs in argument order.
- `task::select(a, b)` returns `Either::Left` or `Either::Right` and drops the losing branch. Consecutive creations on the same thread alternate which branch gets the first poll. Each instance keeps its order. There is no strict fairness guarantee across tasks or threads.
- `task::select_biased(a, b)` always polls the left branch first.
- `join`, `select` and `timeout` store their branches in place. Large values increase the parent future's size. Consider putting them on the heap.
- `task::yield_now().await` yields voluntarily. Common async operations also share a cooperative budget. Long computations need explicit yield points. Outside a nanio task, polling this future yields the OS thread and returns.

One worker polls a task at a time. Repeated wakes during a poll coalesce into one requeue. Native workers have local queues and steal work when idle. The first child spawned in a poll normally starts on the local queue. Tasks may migrate across polls.

## Wakers

Native entry points suit nanio operations and futures following the native wake protocol. A custom future can call `task::Signal::current()?` before returning Pending and arrange for `signal.wake()` on an event. Native `Context` uses a no-op waker. A future relying solely on `cx.waker()` can wait indefinitely there.

For futures relying on a standard waker, import `nanio::compat`.

| Call | Purpose |
| --- | --- |
| `compat::block_on(&rt, future)` | Drive a root on this thread |
| `compat::spawn_on(&handle, future)` | Submit to a specific runtime |
| `compat::spawn(future)` | Submit to the current runtime |
| `compat::waker(&signal)` | Convert a native signal to a standard waker |

The submission entry point determines the child wake protocol. Both paths share `JoinHandle` and can await each other. Standard tasks use dedicated threads started on demand, up to the native worker count by default, and share the root I/O ring. Other libraries' private drivers and thread contexts are outside nanio's scope.

Rattle's standard library allows dynamic waker operations to panic. The compatibility entry points preserve that condition. Keep `#![total]`, mark the relevant call paths `#[partial]` and select the `std` application profile as in `bash tools/build.sh verify tests/standard.rt standard std`. Native entry points and combinators retain their no-panic preconditions. See the [standard-waker tests](../tests/standard.rt).

## Synchronization

| Module | Calls | Behavior |
| --- | --- | --- |
| `sync::Mutex` | `lock`, `try_lock` | Unlock on guard drop. The first waiter gets a reservation and passes it on if cancelled. |
| `sync::RwLock` | `read`, `write` and their `try_*` variants | Queued writers take priority over later readers. |
| `sync::Semaphore` | `acquire`, `acquire_many`, `add_permits`, `close` | Reserve permits for a contiguous FIFO prefix. Guard drop returns permits and cancellation transfers reservations. |
| `sync::Notify` | `notified`, `notify_one`, `notify_waiters` | Store up to one single notification without waiters. Broadcasts reach waiters created before their first poll. |
| `sync::mpsc` | `channel(capacity)`, `send`, `recv`, `reserve`, their `try_*` variants and `close` | Capacity must be positive. Waiters get slots in order. Drain buffered messages after close, then receive `Ok(None)`. |
| `sync::oneshot` | `channel()`, `send`, `try_recv` or await the receiver | One successful receive. Dropping the receiver removes its wake target and a subsequent send returns the value. |

Both channels use `sync::SendError<T>` with fields `error` and `value`. It and `nanio::Error` implement `std::error::Error`. Formatting a send error omits the message contents. In a function returning `nanio::Result`, `tx.send(value).await?` converts a failure to `nanio::Error` and discards the message. Match `Err(failed)` to recover `failed.value`.

Cancelling a pending send also drops its value. To recover the message if waiting times out, acquire a slot first. This expression returns a `sync::SendResult<T>` and preserves the original message on both failure paths.

```rattle
match timeout(d, tx.reserve()).await.flatten() {
    Ok(permit) => permit.send(value),
    Err(error) => Err(nanio::sync::SendError { error, value }),
}
```

The caller owns `value` throughout the wait. Dropping a permit passes on the slot. Closing the receiver invalidates outstanding permits. See the [primitive tests](../tests/primitives.rt).

## Time

`time::Duration` represents a length of time and `time::Instant` a monotonic timestamp. Compute a deadline with `Instant::now()?.checked_add(d)`. Overflow returns `None`. `elapsed()` and `duration_since(earlier)` return durations, clamping reversed differences to zero.

`sleep` and `timeout` accept durations. `sleep_until` and `timeout_at` accept deadlines. Timeouts poll the inner future first, so it wins simultaneous readiness. Expiration drops the future and cannot preempt a running poll. `interval` rejects a zero period or an overflowing first increment. The first tick is immediately due and subsequent deadlines follow the original cadence.

## TCP

Use `net::TcpListener::bind("127.0.0.1:0".parse()?)?` to request a free port. Pass `listener.local_addr()?` to `net::TcpStream::connect` and await it. IPv6 loopback uses `"[::1]:0"`. Addresses use `std::net::SocketAddr`. Parse errors convert to `Error::InvalidInput` via `?`. These calls take numeric addresses and perform no DNS lookups.

`accept` returns a stream. Inspect both endpoints with `local_addr()` and `peer_addr()`. Use `write` or `write_all` to send and `shutdown_write().await` to half-close while retaining the ability to read.

A single `read` consumes bytes only in the poll that returns Ready. If it loses a `select` race or expires in a timeout, undelivered bytes remain readable. A cancelled `read_exact` may already have consumed a prefix and changed the buffer. To resume precisely, use individual reads and track progress yourself.

## Files

`fs::File` exposes `open`, `create`, `create_new` and `open_read_write`. The methods `read_at`, `write_at`, `read_exact_at` and `write_all_at` take explicit offsets. Concurrent operations do not share a file cursor. Use `sync_data` or `sync_all` for synchronization.

Cancelling a pending single `File::read_at` leaves the caller's buffer unchanged. A multi-operation exact read may have changed a prefix. File and TCP transfers are limited to 256 KiB per operation. The exact-read and write-all methods handle short transfers. Cancelling an operation cannot undo file changes or transmitted data.

The `fs` module also provides `read`, `write`, `rename`, `create_dir`, `remove_file` and `remove_dir`. Paths use UTF-8 and reject embedded NUL bytes. Whole-file reads keep the contents in memory.

## Observability and shutdown

`rt.metrics()` reports configured native `workers`, started `compat_workers`, `tasks`, `ready` and `pending_io`. Task and ready counts include compatibility tasks. Roots run separately. Pending I/O includes timers, staged submissions and outstanding completions. Queues are sampled independently, so metrics can change during a snapshot.

`rt.shutdown()` and runtime drop reject new submissions and cancel waiting tasks and I/O, including detached work. Shutdown outside a task waits for threads to exit. Inside a task it detaches threads to avoid joining the calling thread. Running user code cannot be interrupted forcibly. For tracing, set `NANIO_LOG=1`. See [runtime design](runtime.md) for kernel cancellation and buffer lifetimes.

## Building an application

### Bazel

Follow the [quick start](../README.md#quick-start) to set up Rattle. The [example targets](../examples/BUILD.bazel) use Rattle's `rattle_binary` rule. Each declares its own entry file and depends on `//:nanio` and `@rattle//library/std`. The [nanio library](../BUILD.bazel) pulls in `//dispatch` and the C bridge. The binaries set `cc_deps = []` to link that bridge and list the foreign contracts under `nanio::ffi`. Before publishing each example, the build checks the operation codes and compares the verdict's assumptions with [the reviewed declarations](../ffi/assumptions.txt).

```sh
bazel build //examples:basic //examples:echo
./bazel-bin/examples/basic
python3 tests/interop.py bazel-bin/examples/echo
```

### Standalone compiler and Make

Use Rattle `3237c14` on `PATH`, the matching precompiled standard library, a C toolchain, liburing development files, Bash, Make and GNU command line tools. The tests also use Python 3. Set `RATTLE_LIB` to the directory containing `core.rti`, `std.rti` and their companion files if they are outside `<prefix>/lib/rattle`. Set `LIBURING` for a custom prefix with `include/` and `lib/`. Otherwise the compiler and linker use their default search paths.

With the checkout from the quick start, you can prepare those files from the nanio root in Bash.

```bash
export PATH="$PWD/../rattle/rattle/build:$PATH"
export RATTLE_LIB="$PWD/build/rattle-lib"
bazel build --output_groups=code @rattle//library/{core,os,access,heap,global,alloc,std}
mkdir -p "$RATTLE_LIB"
for crate in core os access heap global alloc std; do
    cp bazel-bin/external/rattle+/library/"$crate"/"$crate".{rti,rtc,rtg,rto} "$RATTLE_LIB/"
done
```

Run `bash tools/build.sh verify path/to/main.rt app` from the project root to produce `build/app`. The build uses the [example AnTT rules](../examples/proofs/Lib.antt) when the application's directory has no proof files. If you supply your own `proofs/Lib.antt`, add the `ready` rules from `Rattle.nanio.specs` to your `default_tactic`.

The first verification uses curl to download the pinned Rattle source archive or reads a local archive from `RATTLE_SOURCE`. It checks the SHA-256 digest and verifies the Linux models and standard library. Allow at least 12 GiB of disk space. `RATTLE_THREADS` sets verification parallelism and defaults to eight. `make clean` deletes the default `build/` directory including its standard library cache.

`make faults` uses a separate development build to inject ring wake and cancellation failures, then runs the native suite without `IORING_FEAT_EXT_ARG`. The persistent async cancellation failure case needs kernel support for synchronous cancellation.

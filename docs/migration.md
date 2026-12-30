# Migrating to the current API

Start with handle lifetimes, notification timing and branch order. Code that still compiles can behave differently in these three areas.

## Behavioral changes

| Situation | Current behavior | What to change |
| --- | --- | --- |
| Discarding the handle after spawning | Drop requests cooperative cancellation | Use `spawn(work())?.detach();` for background work. Keep the handle to receive the result. |
| Passing a handle to a timeout or race | An owned handle drops with the losing future | Pass `&mut job` to stop waiting and keep the task. Use `job.abort_and_wait().await?` to observe cancellation. |
| Both branches are ready | Consecutive `select` calls on a thread alternate the first branch polled | Use `select_biased` for left priority. |
| Constructing `note.notified()` before a broadcast and awaiting it afterwards | The waiter observes that broadcast | Construct the waiter after the broadcast to wait for the next one. |
| Sending fails | `sync::SendError<T>` carries `error` and `value` | Match `Err(failed)` to recover the value. Conversion to `nanio::Error` via `?` discards it. |
| Cancelling a pending send | The send future drops its message | Await `tx.reserve()` first, then call `permit.send(value)`. Closing the receiver invalidates the permit and a failed send returns the value. |

See the tests for [ownership](../tests/ownership.rt), [channels and broadcasts](../tests/primitives.rt) and [poll order](../tests/scheduling.rt).

## Call replacements

| Previous API | Current API |
| --- | --- |
| `Runtime::with_depth(n, d)` | `Runtime::builder(n).ring_depth(d).build()` |
| `rt.block_on(f)` with `f` returning `nanio::Result<T>` | `rt.run(f)` flattens the errors. Keep `rt.block_on(f)` to distinguish the two layers. |
| Top-level `spawn`, `spawn_tracked`, `join`, `select`, `Either` and `JoinHandle` | Import from `nanio::task`. Native methods remain on `Runtime` and `Handle`. |
| `nanio::current()` | `task::Signal::current()` or `Handle::current()` for the runtime handle alone |
| `yield_now().await?` | `task::yield_now().await` returns `()` |
| `job.join()` | `job.blocking_join()` on a mutable handle, or `job.await` inside a task |
| `Error::WouldBlock` from blocking in a task | `Error::BlockingInRuntime`. A nonblocking operation that cannot proceed still returns `Error::WouldBlock`. |
| `rt.block_on_std(f)` | `compat::block_on(&rt, f)` |
| `rt.spawn_std(f)` and `handle.spawn_std(f)` | `compat::spawn_on(&rt.handle(), f)` and `compat::spawn_on(&handle, f)` |
| `nanio::spawn_std(f)` and `signal.waker()` | `compat::spawn(f)` and `compat::waker(&signal)` |
| `time::now()?` | `time::Instant::now()?` and `at.duration_since(start)` |
| `sleep_ms(n)` | `sleep(Duration::from_millis(n))` |
| `sleep_until(duration)` and durations from `tick()` | Use `Instant` for deadlines and scheduled ticks. Delays use `Duration`. |
| `TcpListener::bind(ip, port)` and `TcpStream::connect(ip, port)` | Pass a `SocketAddr`, as in `TcpListener::bind("127.0.0.1:0".parse()?)?` or `TcpStream::connect(listener.local_addr()?).await?` |
| `local_port()?` and `peer_port()?` | `local_addr()?.port()` and `peer_addr()?.port()` |
| `stream.shutdown().await` | `stream.shutdown_write().await`. Runtime shutdown remains `rt.shutdown()`. |

Native entry points retain Rattle's no-panic requirements. Use `nanio::compat` and the `std` build profile for futures that require a [standard waker](api.md#wakers).

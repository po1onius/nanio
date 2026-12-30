# Runtime design

The [API guide](api.md) describes the public interface. This document follows tasks through scheduling, synchronization and kernel I/O. See the [project overview](../README.md) for platform requirements.

## Task lifecycle

The [scheduler](../src/runtime.rt) pins a worker task's future and completion publisher together on the heap. The owning `Job` moves through ready queues. A `JoinHandle` owns the exclusive right to take the output. Dropping a live handle requests cancellation. `detach()` disarms that responsibility first. A pending task needs no separate allocation for its eventual output. A successful completion allocates the output, which is released when taken or when the last owner drops.

When a poll returns Ready, [`Running`](../src/runtime/completion.rt) drops the future in place before `Delivery` takes the publisher and writes the result. Dropping a `Delivery` that still owns the publisher publishes cancellation. Publication writes the result and takes the waiter under the lock, then sends the notification after unlocking. A blocking waiter listens on a condition variable before taking the lock to check the result. An async waiter registers a `Signal` under the lock. An in-progress poll can finish before cancellation takes effect. A concurrent cancellation cannot overwrite a produced result.

`try_join`, `blocking_join` and async polling share a completion slot. When pending, `try_join` leaves the wake target alone, `blocking_join` installs a thread notification and polling registers a task signal. Both synchronous methods borrow a mutable handle. Inside a task `blocking_join` returns `BlockingInRuntime` without consuming the right to take the output. Taking a value, observing cancellation or confirming prior consumption releases the slot reference and disarms cancellation on drop. The control block remains available for querying the original task ID. `abort_and_wait` requests cancellation and then awaits the outcome, including any value completed concurrently. `abort` reports whether the request was accepted.

`spawn` and `spawn_tracked` use the same scheduling and delivery machinery. The latter remembers the initial future via `Seen<F>` in the proof. Each endpoint holds a `Half` paired with the completion slot, enforcing at most one publication and one successful take. This proof state needs no extra runtime locks.

## Waking and cancelling tasks

The [native control word](../src/runtime/control.rt) lives separately from the task. A native `Runnable` has one owner at any time, either a queue, a worker or a worker's parking table. Signals reference only the control state. Task IDs never wrap within a runtime. Exhaustion returns `Error::Exhausted`.

Each native worker can retain one recently finished control block. On the next submission it replaces the ID, runtime handle and control word only if `Arc::get_mut` confirms exclusive ownership. An outstanding signal, waker or handle forces a new allocation.

| Control word field | Meaning |
| --- | --- |
| `QUEUED` | A wake or requeue has been requested. New and yielding tasks can already be in a queue with this flag clear. |
| `CANCEL` | Drop before the next poll. Setting this flag also requests a requeue. |
| `FINISHED` | The task ended. Old signals cannot resume it. |
| Bits 3–10 | Native worker holding the parked task, from 0 to 255 |
| Bits 11 and above | Parking slot plus one. Zero indicates no slot. |

Starting a poll consumes wake and cancellation flags. On Pending, the worker holds its queue lock and tries to replace zero atomically with the encoded parking location.

1. If a wake set the request bit first, the replacement fails. The worker puts the task back in its ready queue.
2. If the worker published the location first, the first waker to set the request bit takes responsibility for retrieval. It acquires the same queue lock and checks the task ID again. Later wakes merge their request bits.

A worker waking one of its own tasks can defer a location and ID until the next dequeue. Cross-thread and cross-runtime wakes and cancellation use synchronous routing. Local completions can resume several waiters under one lock. Shutdown sets the closed flag, drains queues under their locks and drops tasks after unlocking.

## Scheduling and cooperation

Each native worker has a [FIFO ready queue](../src/runtime/queue.rt) and a [parking table](../src/runtime/parking.rt). External submissions rotate across workers. Within a poll, small batches of children start locally and large batches are distributed in chunks. After collecting local completions, an idle worker can steal even with pending I/O. Stealing tries a nonblocking lock and moves about half a queue of at least two tasks, up to 32 at once. Submission or direct resumption retries work sharing when the ready length reaches a multiple of 32. Global FIFO ordering is unspecified.

With multiple workers, the scheduler samples the monotonic clock every 16 polls, restarting sampling when the queue empties. If a span of continuous polling reaches 128 µs, the worker tries to distribute remaining work. For 5 ms the source and receiving queues prefer to resume their own tasks when idle. This reduces immediate migration of newly distributed computation. While a queue is busy or after the preference expires, a waking worker can take the task locally to reduce cross-core lock and channel handoffs. The preference leaves stealing enabled.

`Runtime::run` drives the root via `block_on` and combines the two layers of `nanio::Error`. The calling thread runs the root, which can borrow caller data. Worker tasks can migrate between polls and must allow thread-local state to change. An explicit `Handle` determines the destination when submitting across runtimes.

Continuously ready locks, permits, channels, notifications, joins and I/O share a budget of 128 per poll. Exhaustion requests rescheduling while keeping existing registrations intact. CPU-bound code should periodically call `task::yield_now().await`. A yielding worker task requeues on the next turn. Roots and compatibility tasks use the same thread-local flag to decide whether to repoll immediately.

## Standard wakers and combinators

[`compat::block_on` and `compat::spawn_on`](../src/runtime/compat.rt) build standard wakers from `Arc<Parker>` and `Arc<Control>` respectively. A compatibility task uses bit 3 to represent parking without a table slot encoded in the word. Wakers queue task IDs. Workers remove tasks from the table before polling and put them back before publishing the parked state. A wake during a poll triggers immediate requeue. The same flags handle completion, cancellation and stale wakes.

Standard tasks allow user code and destructors to panic. On normal successful return from a standard root, the caller can use the future's completion contract given initial pollability. Dedicated threads start on demand. `Builder::compat_workers` sets their maximum, defaulting to the native worker count. Workers hold strong references to the compatibility task table. The runtime retains a weak reference, ready IDs and thread handles. Shutdown wakes all compatibility threads and the final owner drops parked tasks. Native-only applications start no compatibility threads.

[`Active`](../src/task.rt) holds a pinned future or a completion marker in place. Both completion and cancellation replace the future with the marker. `join` retains an early branch's output and drops the completed future immediately. `select` uses a thread-local toggle at creation to choose the first side and keeps that order through later polls. `select_biased` always starts on the left. Both drop the losing branch in place. `timeout` and `timeout_at` poll the user's future before the timer. Dropping an owned handle requests cancellation. Dropping a mutable borrow only ends that wait.

## Synchronization

[Wait queues](../src/sync/waiters.rt) use indices to link neighbors and reuse released nodes. Insertion, cancellation and removal at the head avoid full scans. Notifications enter the scheduler after the internal lock is released.

- **Locks.** Mutex unlock reserves the value for the first waiter and takes its signal. Cancellation transfers this reservation. A `Box<T>` keeps the address stable as ownership moves between lock and guard. An RwLock reuses the box across consecutive writes. The first reader after a write creates a shared `Arc`. A writer recovers exclusive ownership after acquiring all permits. Read guards release the `Arc` before returning permits. Both write paths use an [exclusive slot](../src/sync/ledger.rt). Returning a value requires a token from its original slot and the slot must be empty.
- **Semaphore.** Each waiter records its requested amount. Allocation reserves permits in FIFO order until the first unsatisfied request. A single release can wake multiple readers. `available_permits()` excludes reservations. Cancellation refunds and redistributes them. Closing revokes unused reservations.
- **Oneshot.** Task completion and oneshot share an [output slot](../src/output.rt) in a waiting, published or consumed state. A receiver releases its shared reference upon successful receipt or confirmed closure. Early drop clears the signal and destroys any unclaimed value outside the lock.
- **Bounded MPSC.** Each receive makes room for a queued sender in order. Enqueue and reservation consumption are one transition. New senders cannot take reserved space. Cancellation passes the slot on. A `mpsc::Permit` from `reserve` or `try_reserve` holds an assigned ticket. Immediate reservations create a ticket, queued ones transfer the original winning ticket. A permit send consumes the ticket and enqueues under one lock. Closing empties the wait queue. An unused permit then returns the original value on a failed send. Messages arrive in enqueue order. Senders share an `Arc<Producers<T>>`. The last sender closes writes and wakes the receiver. Buffered messages remain available.
- **Notify.** If a selected waiter cancels before consuming `notify_one`, the notification passes on or becomes a stored permit. `notified()` records an `Arc` for the current broadcast generation under lock. `notify_waiters` switches an observed generation under the same lock and marks queued requests. A previously created waiter observing a changed generation on first poll completes without consuming a single notification. A live reference prevents pointer reuse.

## Rings and kernel requests

Construction creates a shared ring so unsupported or denied io_uring access fails early. A worker tries to create a private ring on first driver use and falls back to the shared ring on failure. The root and fallback paths use an on-demand completion thread. A private ring's worker drains completions between polls and before sleeping.

An [I/O future](../src/driver/operation.rt) can be fresh, waiting or finished. Only a fresh operation can bind a descriptor or an output buffer. The driver borrows transfer parameters when checking results. Repolling a pending operation reuses its driver and ID and updates its wake target.

The [driver](../src/driver.rt) uses a [registry](../src/driver/registry.rt) to issue 64-bit IDs. The low 32 bits hold a slot and the next 31 bits hold a generation. Slots retire on generation exhaustion. Zero is reserved for wakeups and the high bit marks cancellation acknowledgements. The original completion releases request resources. Submission and completion share the registry lock. User tasks, wake delivery and blocking kernel waits run outside it.

### Buffers and sockets

The [C interface](../ffi/uring.c) keeps addresses, paths, time arguments and data stable while the kernel can access them. Each ring budgets 512 KiB for buffer reuse. Each slot costs its largest requested payload, at least 4 KiB. Submissions beyond the budget can proceed and free their buffers on completion. The budget excludes C metadata and temporary in-flight storage. Readability waits and heap timers require no data buffers.

For regular file reads and writes, a matching completion at the queue head immediately after submission can return directly. Otherwise the driver retains a signal and descriptor reference. User buffers participate only during copies. `fs::read` copies into the result vector's tail and truncates at EOF.

TCP endpoints use `SocketAddr`. Rattle encodes the platform layouts of `sockaddr_in` and `sockaddr_in6`. C checks lengths and address families. Connect copies the address into stable storage for the request. Address queries include IP and port, plus IPv6 flow and scope information. Socket creation, binding, listening, address queries, options and final descriptor closure use short POSIX calls. Connect, accept and write shutdown use io_uring.

Sends first try `MSG_DONTWAIT` and `MSG_NOSIGNAL`. Backpressure triggers a copy and asynchronous submission. Each nonempty receive uses `POLL_ADD` for readability. On readiness a nonblocking receive writes directly to the caller's buffer in that poll. If another reader consumed the data first, the operation waits again.

Private rings batch up to 16 readability requests within the ring depth and flush staged entries before draining completions. For cancellation before submission, `unstage` removes the entry and emits `-ECANCELED` with the original ID. This record or a kernel completion of the original request permits reclamation. A cancellation acknowledgement alone cannot free the slot. Late open and accept completions close returned descriptors.

### Waiting and shutdown

A worker with kernel requests or timers can sleep in io_uring. External enqueue submits a no-op when a worker is waiting on its ring. Completion processing periodically probes through liburing to let the kernel move overflowed events back into the ring, even when another task keeps yielding.

Under the registry lock the driver rechecks the pending count, reads the next deadline and publishes the waiting state. Earlier notifications are remembered. Later ones submit a no-op. Removing the last timer from another thread interrupts a published wait. Wake submission makes up to three attempts and a subsequent enqueue can retry. Each kernel wait is bounded by 100 ms. Kernels without `IORING_FEAT_EXT_ARG` use `ppoll` for ring readability. An idle thread without pending work sleeps on a condition variable.

Shutdown marks the registry and queues cancellations. A drain handles up to 64 cancellation requests. When `IORING_OP_ASYNC_CANCEL` submission fails or yields an unexpected error, a drain can attempt one synchronous cancellation outside the lock with a 1 ms limit, requeuing on failure. Reclamation checks the complete ID including generation. Total shutdown time depends on the kernel completing original requests.

## Timers

`Instant` holds a monotonic nanosecond value below 2⁶³. `sleep_until` and `timeout_at` take instants. Relative waits compute deadlines from `Duration` at initial registration. `Interval::tick` first checks the next instant for overflow. It advances the period only on success and preserves progress on failure or cancellation.

Private rings supporting `IORING_FEAT_EXT_ARG` use a [min-heap](../src/driver/registry/timers.rt) of deadlines. Slots store reverse indices. An already ordered insertion appends once. Other insertions and removals move entries along the path and update reverse indices. Registration and cancellation take O(log n), and reading the next deadline takes O(1). The nearest deadline determines the kernel wait. One wake can cover multiple timers. Busy workers also check the heap head periodically. Shared rings and older kernels use `IORING_OP_TIMEOUT` per timer.

The driver measures late kernel wakeups and may end a subsequent long wait slightly early. The adjustment is capped at a quarter of the remaining time and 250 µs. After waking, the driver reads the clock again and leaves unexpired timers in the heap. This can add a kernel wait. Load and clock scaling still affect latency.

## Verification and tracing

[Dispatch contracts](../specs/Job.antt) and [proofs](../proofs/Job.antt) preserve concrete future state across type erasure. Construction checks initial state, thread transfer and no-panic obligations for polling and drop. Each poll borrows the pinned task, calls the vtable method, verifies the resulting state and ends the borrow. Erasure adds no external axioms.

The [proof guide](proof-architecture.md) details invariants and counterexamples. Queue order, parking and atomic control transitions have individual proofs. Concurrent tests exercise interactions among scheduling, external events and thread-local state. Rattle checks MIR contracts. The build checks the verdict against [fixed declarations](../ffi/assumptions.txt) and `make sanitize` exercises the C layer. Set `NANIO_LOG=1` to trace scheduling, submission, completion, cancellation and shutdown. Benchmarks clear this variable.

# Rattle proof architecture

This guide starts with what a caller can prove and follows the evidence through the runtime. See [runtime design](runtime.md) for scheduling and system calls, and the [project overview](../README.md) for the build.

## Caller guarantees

The [contract tests](../tests/contracts.rt) import the compiled nanio interface just like an application. They add the [`ready` rules](../specs/Lib.antt) to the [default tactic](../tests/proofs/Lib.antt) and use no test-specific proof lemmas.

```rattle
#[partial]
async fn delayed(value: u8, pause: bool) -> u8
    ensures { result ≡ value }
{
    if pause { yield_now().await; }
    value
}

#[partial]
fn submitted(rt: &Runtime, value: u8) -> Result<u8>
    ensures output { (v : _) → result ≡ Ok v → v ≡ value }
{
    rt.spawn_tracked(delayed(value, true))?.blocking_join()
}
```

For any input `value`, every successfully returned `v` satisfies `v ≡ value`. Submission may fail and completion has no time bound. The same relation survives asynchronous waiting. The `children` test submits one child through a `Handle` and another from the current task.

| Entry point | What the caller can use | Where to look |
| --- | --- | --- |
| `Runtime::builder(n).ring_depth(d).build()` | Success gives n queues and thread handles, and `metrics().workers` equals n. Worker counts are 1–256 and depth is 2–32,768. | [Construction and metrics](../src/runtime.rt) |
| `compat::block_on(&rt, f)` | An initially pollable future that returns successfully satisfies its completion contract. Its panic conditions remain in force. | [Entry point](../src/runtime/compat.rt), [caller](../tests/standard.rt) |
| `run(f)` | Flattening preserves the successful value. Errors come from failure to enter the runtime or from the future. | [Root](../src/runtime.rt), [caller](../tests/contracts.rt) |
| `block_on(f)` | The success value comes from the supplied future. On failure the future has been dropped. | [Root](../src/runtime.rt), [loop invariants](../proofs/Invariants.antt) |
| `join(a, b)` | Each output corresponds to its input position, even when one side finishes many polls earlier. | [Branches](../src/task.rt), [proofs](../proofs/Combinators.antt) |
| `select`, `select_biased`, `timeout`, `timeout_at` | The completed branch's return contract and the dropped branch's cancellation contract apply. | [Progress](../specs/Progress.antt), [timeouts](../src/time.rt) |
| `task::spawn(f)`, `compat::spawn(f)` | The same `JoinHandle<T>` cannot deliver twice. | [Completion slot](../src/runtime/completion.rt) |
| `spawn_tracked(f)` | Each successful result also satisfies the submitted future's completion relation. | [Submission](../src/runtime.rt), [delivery](../src/runtime/completion.rt) |
| Mutex and RwLock guards | Dereferencing reads the held value. A mutable borrow writes its updated value back to the guard when it ends. | [Mutex](../src/sync/mutex.rt), [RwLock](../src/sync/rwlock.rt) |
| `mpsc::Sender` | Failed sends return the input value. Async reservations issue a permit from that sender. | [Channel](../src/sync/mpsc.rt), [caller](../tests/contracts.rt) |
| `Instant` | Representable arithmetic is exact. Adding a duration then subtracting the start recovers that duration. | [Time](../src/time.rt), [caller](../tests/contracts.rt) |
| `oneshot::Receiver` | `try_recv` and polling together permit at most one successful receive. | [Oneshot](../src/sync/oneshot.rt) |
| `File::read_at` | Success cannot exceed buffer length. Cancellation leaves the buffer unchanged. | [Read operations](../src/io.rt), [file API](../src/fs.rt) |
| `Interval::tick` | Success returns the scheduled deadline and advances one period. Failure and cancellation preserve progress. | [Interval](../src/time.rt) |

## Polling and drop from a common starting point

`Future.reaches` keeps the starting future fixed throughout a composite operation. This lets callers trace the delivered result back to the original input across multiple polls. [Progress.antt](../specs/Progress.antt) defines three relations.

- `Polling` witnesses a reachable Pending state in the current slot.
- `Completed` supplies a reachable Ready state, its output and corresponding `Drop.dropped` evidence. This evidence lets the caller end internal borrows.
- `Canceled` supplies a reachable Pending state and evidence of its destruction. The branch's `canceled` contract then constrains side effects.

`Active<F>` polls and cancels in place. An outer `Join` maintains two independent branch relations. On Pending, each side holds either its live future or a cached result traceable to that side. Cached results survive later Pending polls. On Ready, each output carries its own origin.

The `interrupted` test puts two mutable borrows into a join and races it against a third future. A completed branch may already have written even if the join loses. The test proves that at least one side retains its original value and exercises both completion orders. Cancellation cannot roll back completed side effects.

An isolated experiment at `efbf1e2` exposed a gap. Clearing a cached result after one side finished and the other yielded could pass verification while changing the winner of `select(join(...), yield_now())`. Constraining the initial write alone still allowed premature removal. Separate contracts now cover insertion, retention across polls and delivery. Callers also check the output order for arbitrary inputs.

## Pinning, dispatch and delivery

The [dispatch interface](../dispatch/src/lib.rt) models the object and its completion status with `Step.valid`. Native `advance` requires an unfinished state on entry. Its return value determines the new state. [Job](../src/job.rt) preserves this logical bit after type erasure. [Handwritten proofs](../proofs/Job.antt) cover pinned borrowing, vtable calls, ending borrows and destruction. Ready queues accept only unfinished jobs. `AfterPoll` distinguishes no remaining task, voluntary yield and waiting for an event. It lacks a `Drop` implementation, so the worker must pass it to a queue or the shutdown cancellation path.

The [output slot](../src/output.rt) models a waiter or an optional published result. A waiting slot allows registration or publication. Publication takes the current waiter. Taking a value requires a finished slot. Task completion and oneshot share these transitions, with each outer layer controlling destruction of signals and user values.

A completion slot uses `KeyedMutex` to bind its source and the identities of its two endpoints. Each endpoint has a pair of `Half` values. The lock holds one half and the publisher or receiver owns the other. Counts inside the lock follow the slot phase. Joint updates require matching identities and counts, preventing duplicate publication or receipt. Native jobs drop the completed future before publishing. Dropping a task with a live publisher publishes cancellation.

`try_then_block` checks that nonblocking and blocking takes cannot both succeed. `read_twice` checks the same property across polls. A `JoinHandle` holds a control block and an optional completion reference. Construction binds the slot. Taking or detaching removes that reference, so drop requests cancellation only while it remains present.

The initial slot recorded by `Seen` must agree with any live slot. After receipt, that record still establishes result provenance. Both it and the receiving `Half` take no runtime storage. A handle occupies two pointers on this target. [Ownership tests](../tests/ownership.rt) exercise progress cases such as cancellation and yielding.

Ordinary `spawn` erases the concrete future type. Tracked submission uses `Seen<F>` to preserve its initial model and requires `Completed` for each successful result. Both use the same runtime machinery. The standard-waker path retains its permission to panic.

## Shared state

[Wait queues](../src/sync/waiters.rt) model free, waiting and assigned nodes. The logical view tracks the ordered chain, free list, requests and grants. Enqueue and direct reservation share insertion. It can reuse only the free-list head or append at the end. Counters reflect waiting, ownership and permit quantities. Bounded ranks and sentinels constrain the doubly linked order. Removal of an interior node changes only adjacent links and preserves other requests and allocations. Parking and request tables reuse the free-list [Stack](../specs/Free.antt).

| Object | Invariant or transition under lock | Cancellation or return |
| --- | --- | --- |
| [Semaphore](../src/sync/semaphore.rt) | Available + reserved + issued = capacity. Reserved equals the sum of assigned permits. | Cancellation refunds and redistributes reservations. Forgotten guards remain issued. |
| [Mutex](../src/sync/mutex.rt), [RwLock](../src/sync/rwlock.rt) | The exclusive slot has zero outstanding claims when full and one when empty. | Guards return only to the original empty slot. A mutex reservation passes from a cancelled head to the next waiter. |
| [MPSC](../src/sync/mpsc.rt) | Messages + reservations ≤ capacity. Assigned slots account for every reservation. Queued senders leave no free slot to steal. Direct reservation preserves order. Enqueue at tail, receive at head. | Dropping a waiter or permit refunds capacity. Senders share one owner. Its final drop closes writes. |
| [Notify](../src/sync/notify.rt) | A stored permit excludes queued waiters. Broadcast produces as many signals as there were queued requests. Runtime tests check generation changes before the first poll. | A single notification transfers or returns to storage. Broadcasts are never reissued on cancellation. |

[Issuance and return](../src/sync/ledger.rt) use Rattle's `Element`. [Permit proofs](../proofs/Permits.antt) check the algebra of splitting and combining amounts. Binding token identity to the lock key keeps returns within outstanding amounts across unlocks, waits and guard transfers. Allocation loops decrease the waiter count and leave no satisfiable positive request at the head on exit.

Broadcasts and semaphore grants use `Batch` to record starting and ending queues and the signal sequence. Each step takes the current head, writes the proper assignment to its slot and preserves all other requests and grants. [Batch proofs](../proofs/Grants.antt) append each new signal to the proven sequence. This order describes the list created under the lock. Scheduling determines the execution order of awakened threads.

`Acquire` remembers the requested semaphore and amount. An RwLock reader must acquire one permit from its lock, a writer all of them. A failed attempt to recover exclusivity leaves the shared value in place. Handoffs, refunds and notifications update state under lock and issue an action without `Drop`. The caller consumes it after unlocking. Missing a notification becomes a type error.

## Atomics and queues

The scheduling core is parameterized over driver, compatibility pool and worker types. Its model exposes runtime configuration without recursively expanding references among tasks, drivers and threads. The worker construction loop decreases the remaining count. Destination selection checks bounds. The `peer` used by stealing and distribution must differ from the source.

The [control word](../src/runtime/control.rt) encodes wake, cancellation, completion and parking in one machine word. The [encoding model](../specs/Control.antt) is separate from [atomic ownership](../specs/Word.antt).

1. [Word proofs](../proofs/Word.antt) check creation, sharing, reads, exchange, completion writes and compare-and-exchange. Every readable word satisfies `Legal`, including the observed value on a failed compare-and-exchange.
2. Publishing a parking location requires a compare-and-exchange from zero to a legal location. Native locations recover the original worker and slot. [Bit proofs](../proofs/Control.antt) preserve the location and cancellation bit across requests.
3. `Further` describes successive requests without reset or completion writes. `Preserved` uses induction over their count. After the first request the word stays nonzero, so later requests cannot acquire resumption responsibility again. A finished task stays routed as finished. Request compare-and-exchange requires this property.
4. The [parking table](../src/runtime/parking.rt) requires matching slot and task IDs and preserves other slots. The [ready queue](../src/runtime/queue.rt) gives existing ready work priority and processes deferred local resumption before the previous poll's task. Task accounting includes parked tasks, incoming unfinished work and the return value.
5. Stealing prepends a source suffix to the destination in order. [Queue proofs](../proofs/Lane.antt) check the moved count and preserve the concatenation of source and destination across the operation. Global execution order remains unspecified.

Signals model a root marker and runtime-local task ID. The implementation checks weak references to distinguish runtimes. These local proofs leave the joint history of thread-local state, weak references, kernel notifications and concurrent threads open. See the [Rattle attribution](licenses/Rattle.md) for the atomic example.

## Requests and timers

Each [request slot](../src/driver/registry/requests.rt) has a phase determining legal next steps. Its ID contains a slot and generation. Release checks the reason against the phase and advances exactly one generation, permanently retiring exhausted slots.

| Path | Constraints |
| --- | --- |
| Submission | Start with a `Prepared` slot. Handle rejection, immediate completion and pending submission separately. |
| Waiting and abandonment | Moving from `Waiting` to `Abandoned` retains descriptor and buffer references and the pending count until original completion. |
| Late events | Stale IDs cannot retrieve new generations. The high-bit cancellation tag distinguishes acknowledgements from original completions. |
| Accounting | Pending count equals waiting operations plus unreclaimed abandoned operations plus active heap timers. Total slot cache charges stay within 512 KiB. |
| Cancellation | The [registry](../src/driver/registry.rt) distinguishes kernel cancellation, timer removal and no further action. Only removing an active timer directly decrements pending count. |

The [timer heap](../src/driver/registry/timers.rt) maintains both heap order and reverse indices. Movement permits one temporary hole. [Order](../proofs/HeapOrder.antt) covers parent-child relationships, [indexing](../proofs/HeapIndex.antt) covers the slot-to-heap correspondence and [loop proofs](../proofs/Timers.antt) connect them to actual reads and writes. An already ordered insertion avoids sifting and repeated writes. Normal expiry removes only deadlines at or before the supplied `now`. Shutdown and clock errors can end waits earlier.

[`Io`](../src/driver/operation.rt) separates transfer parameters from registration state. Only a new operation can bind a file and output buffer. Pending preserves transfer arguments and any existing registration token. Cancellation drop leaves caller slices untouched. `File::read_at` carries this guarantee for one read. The `file_race` caller proves the entire slice unchanged if that branch loses a select. An exact read can already have written a prefix. TCP's `nio_try_recv` directly touches the user buffer. Its external declaration leaves the buffer on EAGAIN unspecified, so the implementation and runtime tests cover that behavior.

## Maintaining the proofs

- State the applicable guarantees on success, error, Pending and cancellation. Keep default termination and no-panic checks for pure transitions. Isolate waiting, scheduling and external calls.
- `specs/` defines logical relations, `src/` binds contracts to implementation paths and `proofs/` handles multistep reasoning, loop metrics, erasure and atomic ownership. Review generated fields referenced by handwritten proofs after changing branch or call order.
- `make proof-check` first verifies the unmodified library and callers for both wake paths. The [counterexample runner](../tests/proof_check.py) injects grouped changes in temporary copies. Each replacement must match exactly once. Invalid calls require the expected type or move error at the target line. Logical probes match the expected function and goal. Linear-resource probes check the diagnostic kind and resource origin. Sending the standard-waker example `Twice` through native dispatch fails the no-panic requirement of `SafeAt`. This checks a specific contract and cannot classify arbitrary waker usage. Syntax errors, stale replacements and compiler failures fail the check.
- `make check` runs native and standard entry points, examples, interoperability and fault injection. `make stress` runs an optimized verified build repeatedly. `make sanitize` targets C. Final linking compares the full [external declarations](../ffi/assumptions.txt). Review any changes to those assumptions.

## Verification boundary

`#![total]` sets the default termination requirement. For async functions it applies per poll. Inspect `#[partial]` paths separately. Native builds also default to `#![never_panics]`. The build checks contracts, theorems, typing and a final verdict, retaining `*.verdict` and comparing `*.axioms` against the 17 reviewed C declarations. Fault injection uses a separate unproved program and linker wrappers.

Proofs rely on Rattle's MIR model, the verified standard library and external assumptions. C, liburing, the kernel, linker and machine code have separate trust or test boundaries. The proofs do not guarantee memory or stack availability, scheduler fairness, event delivery, absence of lost wakes across every interleaving, global progress or freedom from deadlock.

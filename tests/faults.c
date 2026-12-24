#include <errno.h>
#include <liburing.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>

static atomic_uint waits;
static atomic_uint interrupts;
static atomic_uint cancellations;
static atomic_uint legacy;
static atomic_uint fallbacks;
static atomic_bool released;
static atomic_uint_fast64_t rejected;
static atomic_bool delivered;

int __real_io_uring_queue_init(unsigned depth, struct io_uring *ring, unsigned flags);
int __real_nio_wait(uintptr_t ring, uint64_t timeout);
int __real_nio_interrupt(uintptr_t ring);
int __real_nio_cancel(uintptr_t ring, uint64_t id, uint64_t tag);
bool __real_nio_peek(uintptr_t ring, uint64_t *id, int32_t *result);

int __wrap_io_uring_queue_init(unsigned depth, struct io_uring *ring, unsigned flags) {
    int rc = __real_io_uring_queue_init(depth, ring, flags);
    if (!rc && getenv("NANIO_TEST_LEGACY")) {
        ring->features &= ~(unsigned)IORING_FEAT_EXT_ARG;
        atomic_store(&legacy, 1);
    }
    return rc;
}

int __wrap_nio_wait(uintptr_t ring, uint64_t timeout) {
    if (!timeout || timeout > 100000000) abort();
    if (!atomic_fetch_add(&waits, 1) && !getenv("NANIO_TEST_SUITE")) {
        while (!atomic_load(&released)) sched_yield();
    }
    return __real_nio_wait(ring, timeout);
}

int __wrap_nio_interrupt(uintptr_t ring) {
    if (getenv("NANIO_TEST_SUITE")) return __real_nio_interrupt(ring);
    atomic_fetch_add(&interrupts, 1);
    return -EAGAIN;
}

int __wrap_nio_cancel(uintptr_t ring, uint64_t id, uint64_t tag) {
    if (getenv("NANIO_TEST_SUITE")) return __real_nio_cancel(ring, id, tag);
    unsigned attempt = atomic_fetch_add(&cancellations, 1);
    if (!attempt && tag && getenv("NANIO_TEST_CANCEL_CQE")) {
        atomic_store(&rejected, tag);
        return 0;
    }
    if (!tag) atomic_fetch_add(&fallbacks, 1);
    if (attempt < 2 || (tag && getenv("NANIO_TEST_CANCEL_BUSY"))) return -EBUSY;
    return __real_nio_cancel(ring, id, tag);
}

bool __wrap_nio_peek(uintptr_t ring, uint64_t *id, int32_t *result) {
    uint64_t tag = atomic_exchange(&rejected, 0);
    if (!tag) return __real_nio_peek(ring, id, result);
    *id = tag;
    *result = -EINVAL;
    atomic_store(&delivered, true);
    return true;
}

uint32_t test_waits(void) {
    return atomic_load(&waits);
}

uint32_t test_resume(void) {
    atomic_store(&released, true);
    return atomic_load(&interrupts);
}

bool test_injected(void) {
    return atomic_load(&cancellations) >= 3 && atomic_load(&fallbacks) > 0 &&
           atomic_load(&interrupts) >= 6 &&
           (!getenv("NANIO_TEST_CANCEL_CQE") || atomic_load(&delivered)) &&
           (!getenv("NANIO_TEST_LEGACY") || atomic_load(&legacy));
}

#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <liburing.h>
#include <limits.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

void nio_log(const char *message, size_t size, uint64_t id, int32_t status) {
    static _Thread_local int enabled = -1;
    if (enabled < 0) {
        const char *setting = getenv("NANIO_LOG");
        enabled = setting && *setting == '1';
    }
    if (enabled && size <= INT_MAX)
        fprintf(stderr, "[nanio] %.*s，编号=%" PRIu64 "，状态=%d\n", (int)size, message, id, status);
}

enum operation {
    SLEEP = 1,
    OPEN = 2,
    READ = 3,
    WRITE = 4,
    SYNC = 5,
    UNLINK = 6,
    MKDIR = 7,
    RENAME = 8,
    CONNECT = 9,
    ACCEPT = 10,
    SEND = 12,
    SHUTDOWN = 13,
    READABLE = 14,
};

struct request {
    uint32_t kind;
    int32_t fd;
    uint64_t offset;
    uint32_t flags;
};

struct packet {
    uint32_t kind;
    uint32_t size;
    uint32_t capacity;
    union {
        struct __kernel_timespec delay;
        struct sockaddr_storage address;
    };
    unsigned char data[];
};

enum { BATCH = 16 };

struct failure {
    uint64_t id;
    int result;
};

struct engine {
    struct io_uring ring;
    unsigned staged;
    unsigned failed;
    struct failure errors[BATCH];
};

static void flush(struct engine *engine) {
    if (!engine->staged) return;
    struct io_uring *ring = &engine->ring;
    struct io_uring_sq *sq = &ring->sq;
    unsigned end = *sq->ktail + engine->staged;
    unsigned left = engine->staged;
    engine->staged = 0;
    io_uring_smp_store_release(sq->ktail, end);
    while (left) {
        int rc = io_uring_enter((unsigned)ring->ring_fd, left, 0, 0, NULL);
        unsigned head = io_uring_smp_load_acquire(sq->khead);
        left = end - head;
        if (rc > 0 || rc == -EINTR) continue;
        io_uring_smp_store_release(sq->ktail, head);
        for (unsigned i = 0; i < left; i++) {
            const struct io_uring_sqe *entry = &sq->sqes[(head + i) & sq->ring_mask];
            engine->errors[engine->failed++] = (struct failure){entry->user_data, rc < 0 ? rc : -EAGAIN};
        }
        return;
    }
}

static bool stage(struct engine *engine, const struct io_uring_sqe *entry) {
    struct io_uring_sq *sq = &engine->ring.sq;
    if (engine->failed + engine->staged >= BATCH) return false;
    unsigned tail = *sq->ktail + engine->staged;
    if (tail - io_uring_smp_load_acquire(sq->khead) >= sq->ring_entries) return false;
    unsigned index = tail & sq->ring_mask;
    sq->sqes[index] = *entry;
    if (sq->array) sq->array[index] = index;
    engine->staged++;
    if (engine->staged == BATCH || engine->staged == sq->ring_entries) flush(engine);
    return true;
}

static bool unstage(struct engine *engine, uint64_t id) {
    struct io_uring_sq *sq = &engine->ring.sq;
    unsigned start = *sq->ktail;
    for (unsigned i = 0; i < engine->staged; i++) {
        if (sq->sqes[(start + i) & sq->ring_mask].user_data != id) continue;
        engine->staged--;
        for (; i < engine->staged; i++) {
            sq->sqes[(start + i) & sq->ring_mask] = sq->sqes[(start + i + 1) & sq->ring_mask];
        }
        engine->errors[engine->failed++] = (struct failure){id, -ECANCELED};
        return true;
    }
    return false;
}

int nio_ring(uint32_t depth, uintptr_t *out) {
    struct engine *engine = calloc(1, sizeof(*engine));
    if (!engine) return -ENOMEM;
    struct io_uring *ring = &engine->ring;
    int rc = io_uring_queue_init(depth, ring, 0);
    if (rc < 0) {
        free(engine);
        return rc;
    }
    if (!(ring->features & IORING_FEAT_NODROP)) {
        io_uring_queue_exit(ring);
        free(engine);
        return -EOPNOTSUPP;
    }
    *out = (uintptr_t)engine;
    return (ring->features & IORING_FEAT_EXT_ARG) != 0;
}

void nio_exit(uintptr_t handle) {
    struct engine *engine = (void *)handle;
    io_uring_queue_exit(&engine->ring);
    free(engine);
}

static int publish(struct io_uring *ring, const struct io_uring_sqe *entry) {
    flush((struct engine *)ring);
    struct io_uring_sq *sq = &ring->sq;
    unsigned tail = *sq->ktail;
    if (tail - io_uring_smp_load_acquire(sq->khead) >= sq->ring_entries)
        return -EBUSY;
    unsigned index = tail & sq->ring_mask;
    sq->sqes[index] = *entry;
    if (sq->array) sq->array[index] = index;
    io_uring_smp_store_release(sq->ktail, tail + 1);
    int rc;
    do {
        rc = io_uring_enter((unsigned)ring->ring_fd, 1, 0, 0, NULL);
    } while (rc == -EINTR);
    if (rc == 1 || io_uring_smp_load_acquire(sq->khead) != tail) return 0;
    io_uring_smp_store_release(sq->ktail, tail);
    return rc < 0 ? rc : -EAGAIN;
}

int nio_interrupt(uintptr_t handle) {
    struct io_uring_sqe entry = {0};
    io_uring_prep_nop(&entry);
    return publish((void *)handle, &entry);
}

int nio_wait(uintptr_t handle, uint64_t timeout) {
    struct io_uring *ring = (void *)handle;
    if (!timeout) return 0;
    struct __kernel_timespec ts = {
        .tv_sec = (int64_t)(timeout / 1000000000),
        .tv_nsec = (int64_t)(timeout % 1000000000),
    };
    if (!(ring->features & IORING_FEAT_EXT_ARG)) {
        struct timespec limit = { .tv_sec = ts.tv_sec, .tv_nsec = ts.tv_nsec };
        struct pollfd fd = { .fd = ring->ring_fd, .events = POLLIN };
        int count = ppoll(&fd, 1, &limit, NULL);
        if (count < 0 && errno != EINTR) return -errno;
        return (fd.revents & POLLNVAL) ? -EBADF : 0;
    }
    struct io_uring_getevents_arg arg = {.ts = (uintptr_t)&ts};
    int rc = io_uring_enter2((unsigned)ring->ring_fd, 0, 1,
                             IORING_ENTER_GETEVENTS | IORING_ENTER_EXT_ARG, &arg, sizeof(arg));
    return rc >= 0 || rc == -ETIME || rc == -EINTR ? 0 : rc;
}

bool nio_peek(uintptr_t handle, uint64_t *id, int32_t *result) {
    struct engine *engine = (void *)handle;
    flush(engine);
    if (engine->failed) {
        struct failure failed = engine->errors[--engine->failed];
        *id = failed.id;
        *result = failed.result;
        return true;
    }
    struct io_uring *ring = &engine->ring;
    struct io_uring_cqe *entry;
    if (io_uring_peek_cqe(ring, &entry) < 0 || !entry) return false;
    *id = entry->user_data;
    *result = entry->res;
    io_uring_cq_advance(ring, 1);
    return true;
}

int nio_cancel(uintptr_t handle, uint64_t id, uint64_t tag) {
    struct io_uring *ring = (void *)handle;
    if (!tag) {
        struct io_uring_sync_cancel_reg reg = {
            .addr = id,
            .timeout = { .tv_sec = 0, .tv_nsec = 1000000 }
        };
        return io_uring_register_sync_cancel(ring, &reg);
    }
    if (unstage((void *)handle, id)) return 0;
    struct io_uring_sqe entry = {0};
    io_uring_prep_cancel64(&entry, id, 0);
    entry.user_data = tag;
    return publish(ring, &entry);
}

static int address_of(struct sockaddr_storage *addr, const uint8_t *ip, size_t len, uint32_t port) {
    char text[INET6_ADDRSTRLEN];
    if (!len || len >= sizeof(text) || memchr(ip, 0, len) || port > 65535) return -EINVAL;
    memcpy(text, ip, len);
    text[len] = 0;
    struct sockaddr_in *v4 = (void *)addr;
    if (inet_pton(AF_INET, text, &v4->sin_addr) == 1) {
        v4->sin_family = AF_INET;
        v4->sin_port = htons((uint16_t)port);
        return sizeof(*v4);
    }
    struct sockaddr_in6 *v6 = (void *)addr;
    if (inet_pton(AF_INET6, text, &v6->sin6_addr) != 1) return -EINVAL;
    v6->sin6_family = AF_INET6;
    v6->sin6_port = htons((uint16_t)port);
    return sizeof(*v6);
}

int nio_socket(const uint8_t *ip, size_t len, uint16_t port, int32_t backlog) {
    struct sockaddr_storage address = {0};
    int n = address_of(&address, ip, len, port);
    if (n < 0) return n;
    int fd = socket(address.ss_family, SOCK_STREAM | SOCK_CLOEXEC, IPPROTO_TCP);
    if (fd < 0) return -errno;
    if (backlog > 0) {
        int yes = 1;
        if (setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes)) < 0 ||
            bind(fd, (struct sockaddr *)&address, (socklen_t)n) < 0 || listen(fd, backlog) < 0) {
            int rc = -errno;
            close(fd);
            return rc;
        }
    }
    return fd;
}

int nio_port(int32_t fd, bool peer) {
    struct sockaddr_storage address;
    socklen_t len = sizeof(address);
    int rc = peer ? getpeername(fd, (struct sockaddr *)&address, &len)
                  : getsockname(fd, (struct sockaddr *)&address, &len);
    if (rc < 0) return -errno;
    if (address.ss_family == AF_INET6) return ntohs(((struct sockaddr_in6 *)&address)->sin6_port);
    return ntohs(((struct sockaddr_in *)&address)->sin_port);
}

int nio_try_recv(int32_t fd, uint8_t *data, size_t len) {
    if (len > INT_MAX) return -EOVERFLOW;
    ssize_t n;
    do {
        n = recv(fd, data, len, MSG_DONTWAIT);
    } while (n < 0 && errno == EINTR);
    return n < 0 ? -errno : (int)n;
}

int nio_try_send(int32_t fd, const uint8_t *data, size_t len) {
    if (len > INT_MAX) return -EOVERFLOW;
    ssize_t n;
    do {
        n = send(fd, data, len, MSG_NOSIGNAL | MSG_DONTWAIT);
    } while (n < 0 && errno == EINTR);
    return n < 0 ? -errno : (int)n;
}

int nio_nodelay(int32_t fd, bool on) {
    int value = on;
    return setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &value, sizeof(value)) < 0 ? -errno : 0;
}

void nio_close(int32_t fd) {
    if (fd >= 0) close(fd);
}

int nio_clock(uint64_t *ns) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return -errno;
    *ns = (uint64_t)now.tv_sec * 1000000000 + (uint64_t)now.tv_nsec;
    return 0;
}

static int prepare(struct io_uring_sqe *sqe, struct packet *p, const struct request *req) {
    int fd = req->fd;
    uint64_t offset = req->offset;
    uint32_t flags = req->flags;
    char *data = (void *)p->data;
    switch (p->kind) {
    case SLEEP:
        if (offset > INT64_MAX) return -EOVERFLOW;
        p->delay.tv_sec = (int64_t)(offset / 1000000000);
        p->delay.tv_nsec = (int64_t)(offset % 1000000000);
        io_uring_prep_timeout(sqe, &p->delay, 0, flags ? IORING_TIMEOUT_ABS : 0);
        break;
    case OPEN: {
        int mode = O_CLOEXEC | O_NOCTTY;
        if (flags == 0) mode |= O_RDONLY;
        else if (flags == 1) mode |= O_RDWR | O_CREAT | O_TRUNC;
        else if (flags == 2) mode |= O_RDWR;
        else if (flags == 3) mode |= O_RDWR | O_CREAT | O_EXCL;
        else return -EINVAL;
        io_uring_prep_openat(sqe, AT_FDCWD, data, mode, mode & O_CREAT ? 0666 : 0);
        break;
    }
    case READ:
        io_uring_prep_read(sqe, fd, data, p->size, offset);
        break;
    case WRITE:
        io_uring_prep_write(sqe, fd, data, p->size, offset);
        break;
    case SYNC:
        io_uring_prep_fsync(sqe, fd, flags ? IORING_FSYNC_DATASYNC : 0);
        break;
    case UNLINK:
        io_uring_prep_unlinkat(sqe, AT_FDCWD, data, flags ? AT_REMOVEDIR : 0);
        break;
    case MKDIR:
        io_uring_prep_mkdirat(sqe, AT_FDCWD, data, 0777);
        break;
    case RENAME:
        if (offset >= p->size || !offset || data[offset - 1]) return -EINVAL;
        io_uring_prep_renameat(sqe, AT_FDCWD, data, AT_FDCWD, data + offset, 0);
        break;
    case CONNECT: {
        memset(&p->address, 0, sizeof(p->address));
        int len = address_of(&p->address, p->data, p->size, flags);
        if (len < 0) return len;
        io_uring_prep_connect(sqe, fd, (struct sockaddr *)&p->address, (socklen_t)len);
        break;
    }
    case ACCEPT:
        io_uring_prep_accept(sqe, fd, NULL, NULL, SOCK_CLOEXEC);
        break;
    case SEND:
        io_uring_prep_send(sqe, fd, data, p->size, MSG_NOSIGNAL);
        break;
    case SHUTDOWN:
        if (flags > SHUT_RDWR) return -EINVAL;
        io_uring_prep_shutdown(sqe, fd, (int)flags);
        break;
    default:
        return -EINVAL;
    }
    return 0;
}

int nio_submit(uintptr_t handle, uint64_t id, const struct request *req,
               const uint8_t *data, size_t len, size_t capacity, uintptr_t *out, int32_t *result) {
    if (!id || (capacity && len)) return -EINVAL;
    size_t size = capacity ? capacity : len;
    if (size > INT_MAX) return -EOVERFLOW;
    struct packet *p = (void *)*out;
    struct io_uring_sqe entry = {0};
    if (req->kind == READABLE) {
        if (p) p->kind = READABLE;
        io_uring_prep_poll_add(&entry, req->fd, POLLIN | POLLRDHUP);
        entry.user_data = id;
        if (req->flags && stage((void *)handle, &entry)) return 0;
        return publish((void *)handle, &entry);
    }
    if (!p || p->capacity < size) {
        free(p);
        *out = 0;
        p = malloc(sizeof(*p) + size + 1);
        if (!p) return -ENOMEM;
        p->capacity = (uint32_t)size;
    }
    p->kind = req->kind;
    p->size = (uint32_t)size;
    if (len) memcpy(p->data, data, len);
    p->data[size] = 0;
    int rc = prepare(&entry, p, req);
    if (!rc) {
        entry.user_data = id;
        rc = publish((void *)handle, &entry);
    }
    if (rc < 0) {
        free(p);
        *out = 0;
        return rc;
    }
    *out = (uintptr_t)p;
    struct io_uring *ring = (void *)handle;
    if ((req->kind == READ || req->kind == WRITE || req->kind == SEND)
        && io_uring_cq_ready(ring)) {
        const struct io_uring_cq *cq = &ring->cq;
        const struct io_uring_cqe *first = &cq->cqes[*cq->khead & cq->ring_mask];
        if (first->user_data == id) {
            *result = first->res;
            io_uring_cq_advance(ring, 1);
            return 1;
        }
    }
    return 0;
}

int nio_copy(uintptr_t packet, int32_t result, uint8_t *dest, size_t len) {
    struct packet *p = (void *)packet;
    if (!p) return -EINVAL;
    if (p->kind == SLEEP && result == -ETIME) return 0;
    if (result > 0 && p->kind == READ) {
        if ((size_t)result > p->size || (size_t)result > len) return -EOVERFLOW;
        memcpy(dest, p->data, (size_t)result);
    }
    return result;
}

void nio_release(uintptr_t packet, int32_t unclaimed) {
    struct packet *p = (void *)packet;
    if (unclaimed >= 0 && (p->kind == OPEN || p->kind == ACCEPT)) close(unclaimed);
    free(p);
}

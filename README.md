# nanio

nanio 是一个面向 x86-64 Linux 的 Rattle 异步运行时。工作线程各自调度任务、按需创建 io_uring 并处理完成事件。根任务和资源受限时的回退路径共用一个环，第一次使用时才启动独立的完成队列线程。任务调度、Future 轮询、同步原语、I/O 登记、取消和资源回收逻辑用 Rattle 实现。C 层负责 liburing、内核持有的缓冲区和少量 POSIX 调用。

## 构建和验证

本项目使用 Guix 的 [chorong 频道](https://github.com/po1onius/cchanl)（测试版本 `a84d064`）提供的 `rattle@0.0-0.3237c14`，以及 liburing、GCC、Bash、GNU Make 和 Python 3。在配置好该频道的 Guix 上执行

```sh
guix shell -m manifest.scm -- make check
```

已有编译环境时可以直接执行 `make check`。脚本会从 Guix 定位缺少的 Rattle 和 liburing。Rattle 需要 x86-64-v3 处理器。建议使用 Linux 6.1 或更新版本。运行环境需要允许 io_uring 系统调用并支持 `IORING_FEAT_NODROP`。回环测试使用 IPv4 和 IPv6。容器的 seccomp 配置可能拒绝 io_uring，初始化失败会返回内核错误码。

| 命令 | 内容 |
| --- | --- |
| `make` | 编译并验证库，生成 `build/nanio.rti`、代码生成接口、目标文件、契约和定理 |
| `make check` | 验证库、测试程序和两个示例，链接并运行全套检查 |
| `make release` | 使用 `-O3 --whole-program` 做最终编译并执行同一套检查 |
| `make stress` | 优化构建后重复运行 100 轮并发测试，再用独立 TCP 客户端互测 |
| `make sanitize` | 对 C 层启用 AddressSanitizer、泄漏检查和 UndefinedBehaviorSanitizer，使用快速 Rattle 构建 |
| `make dev` | 使用 `--unproved` 快速构建和运行测试，适合本地迭代 |
| `make bench` | 构建并运行与 Tokio 的性能对比，生成 `build/bench/results/report.md` |
| `make bench-compare` | 在同一台机器上交错运行原版、当前版和 Tokio，读取负载还会运行 Tokio 实验性 io_uring 版。结果在 `build/bench/compare/` |
| `make bench-check` | 用仓库内的测量记录检查统计和报告生成，只需要 Python 3.10 或更新版本 |
| `make clean` | 移除默认的 `build/` 目录，包括标准库验证缓存 |

首次验证会从固定校验和的 Rattle 源码包校验 Linux 模型和标准库，建议为构建目录预留 12 GiB。后续构建复用 `build/std/`。这些文件只用于构建。可通过 `RATTLE_THREADS` 调整验证并行度，默认值为 8。也可以设置 `RATTLE_LIB`、`RATTLE_SOURCE` 和 `LIBURING`，分别指向配套的 Rattle 标准库目录、源码归档和 liburing 安装前缀。

## 性能对比

[优化后与 Tokio 1.55.0 的实测对照](bench/optimized/report.md)覆盖 1 和 4 个工作线程的批量调度、逐个等待子任务、锁、通道、回环 TCP、文件读写、定时器和挂起任务内存。对照组包含原版 `14df003b7157`，另保留[早期测量](bench/results/report.md)。文件读取另测了 Tokio 自身的实验性 io_uring 驱动。[测试方法与复跑命令](bench/README.md)说明了 CPU 绑定、预热、配对统计、结果校验和适用范围。

## 第一个任务

保存为独立目录中的 `main.rt` 后，在 nanio 项目目录执行 `bash tools/build.sh verify /path/to/main.rt demo` 和 `build/demo`。成功时退出码为 0。

```rattle
#![total]
#![never_panics]
#![targets("x86_64-linux")]

use nanio::{Result, Runtime, spawn};
use nanio::time::sleep_ms;

#[partial]
fn example() -> Result<u32> {
    let rt = Runtime::new(3)?;
    let first = rt.spawn(async move { 17u32 })?;
    rt.block_on(async move {
        let second = spawn(async move {
            sleep_ms(5).await?;
            Ok::<u32, nanio::Error>(25)
        })?;
        Ok::<u32, nanio::Error>(first.await?.saturating_add(second.await??))
    })?
}

#[partial]
fn main() -> u8 {
    if example() == Ok(42) { 0 } else { 1 }
}
```

`JoinHandle<T>` 等待后得到 `nanio::Result<T>`。当任务本身返回 `Result<U>` 时，外层表示调度结果，内层表示业务结果，因此示例使用 `await??`。脚本默认使用 [示例的 AnTT 规则](examples/proofs/Lib.antt)。自带 `proofs/Lib.antt` 时，请把 `Rattle.nanio.specs` 中的 `ready` 引理加入自己的 `default_tactic`。

[回显服务](examples/echo.rt) 在回环地址上选择空闲端口并打印地址。运行 `NANIO_CLIENTS=4 make echo` 接收四个连接，默认接收一个。每个连接独立调度，单次读取超时为 30 秒。设置 `NANIO_LOG=1` 可在标准错误查看中文日志，包括线程启动与退出、任务入队与完成、I/O 编号、操作和返回值。

## 调度和组合

- `Runtime::new(n)` 使用 n 个工作线程和深度 256 的环。`Runtime::with_depth(n, depth)` 支持 1 至 256 个工作线程，环深度为 2 至 32768。内核可向上取整。深度是每个环的提交队列容量，可以同时等待更多请求。纯计算任务只使用启动时预留的共享环。所有工作线程都使用 I/O 时，最多需要 n + 1 个环。
- `block_on(future)` 在调用线程驱动根任务，可借用局部变量和使用非 `Send` 数据。运行时内嵌套 `block_on` 或阻塞式 `JoinHandle::join` 会返回 `Error::WouldBlock`。
- `Runtime::spawn`、`Handle::spawn` 和当前任务内的 `nanio::spawn` 把任务分配给工作线程。每个线程有独立的就绪队列，空闲线程可以窃取积压的任务。同一轮询中创建的第一个子任务优先在本线程运行。任务与输出需要满足 `Send + 'static`。每个任务只会同时被一个线程轮询，轮询中的多次唤醒会合并为一次重新入队。常用的异步操作按轮询共享协作预算，长计算仍应定期 `yield_now().await`。
- `JoinHandle` 可直接等待，也可在运行时外调用 `join()`。丢弃句柄会分离任务。`abort()` 请求协作式取消，已经执行中的一次轮询可以先完成。等待已取消任务会得到 `Error::Cancelled`。运行时先销毁任务 Future 再通知等待者。
- `join(a,b)` 在同一任务内并发驱动两个 Future 并按原顺序返回结果。`select(a,b)` 返回先完成的 `Either::Left` 或 `Either::Right`，同时就绪时左侧优先，未完成的一侧被丢弃。
- `Runtime::metrics()` 给出工作线程数、任务数、就绪数和 `pending_io`。任务数统计运行、就绪和挂起中的工作任务。根任务单独运行。`pending_io` 包括已登记的定时器、暂存的提交和未回收完成事件的请求。各队列分开取样，活跃时不能把这些值当作同一时刻的原子快照。
- `shutdown()` 或丢弃运行时会拒绝新任务，取消等待中的任务和 I/O。在异步任务之外还会等待线程退出。任务内销毁运行时会发起关闭并分离线程，以免当前线程等待自己。不会强制中断正在执行的用户代码。

## 同步和 I/O

| 模块 | 主要接口 | 行为 |
| --- | --- | --- |
| `sync` | `Mutex::lock`、`RwLock::read/write`、对应的 `try_*` | 守卫析构时释放，互斥锁按登记顺序交接。排队写者优先于后来的读者 |
| `sync` | `Semaphore::acquire_many`、`add_permits`、`close` | 按 FIFO 申请许可，守卫自动归还。取消等待会让下一位重新检查 |
| `sync` | `Notify::notified`、`notify_one`、`notify_waiters` | 无等待者时最多存一份单次通知。广播只覆盖已登记的等待者 |
| `sync::mpsc` | `channel(capacity)`、`send`、`recv`、`try_send`、`try_recv`、`close` | 容量为零会报错。依次给排队的发送者预留容量，取消会转交名额。关闭后可读完缓存，随后返回 `Ok(None)` |
| `sync::oneshot` | `channel()`、`send`、直接等待接收端 | 只传一个值。接收端已释放时发送者取回原值 |
| `time` | `sleep`、`sleep_ms`、`now`、`sleep_until`、`interval`、`timeout` | 单调时钟。首次 tick 立即到期，之后按原定周期递增。超时会丢弃内部 Future |
| `net` | `TcpListener::bind/accept`、`TcpStream::connect/read/read_exact/write/write_all/shutdown` | 支持 IPv4、IPv6 数字地址。监听端口 0 可配合 `local_port()`。shutdown 关闭写端 |
| `fs` | `File::open/create/create_new/open_read_write`、`read_at/write_at`、`read_exact_at/write_all_at`、`sync_data/sync_all` | 使用明确的偏移量，并发操作不共享文件游标 |
| `fs` | `read`、`write`、`rename`、`create_dir`、`remove_file`、`remove_dir` | 路径使用 UTF-8，拒绝内嵌 NUL。整文件读取会把内容放入内存 |

创建套接字、绑定、监听、地址查询、选项和最终关闭描述符使用短 POSIX 调用。连接、接受连接、关闭写端和文件操作使用 io_uring。TCP 发送先尝试一次非阻塞 `send`，发生背压后交给 io_uring。小块接收使用 `IORING_OP_RECV`，16 KiB 起先经 io_uring 等待可读，再将数据直接读入调用方缓冲区。单次数据操作上限为 256 KiB，读满和写全接口会处理短读写。

需要跨越轮询的内核操作持有稳定的缓冲区和描述符引用。取消尚未提交的接收操作时直接撤销登记。内核已接收的操作使用 `IORING_OP_ASYNC_CANCEL`，待原始完成事件到达才回收资源。晚到的文件或套接字描述符会关闭。取消无法撤回已发生的网络传输或文件修改。给 `JoinHandle` 套超时只会停止等待，需要结束后台任务时应显式请求取消。

工作线程按截止时间管理定时器。内核支持 `IORING_FEAT_EXT_ARG` 时，同一线程上的定时器和 I/O 共用 `io_uring_enter` 等待，只有单调时钟到达截止时间才正常返回。共享环以及缺少这一特性的内核使用 `IORING_OP_TIMEOUT`。详见[调度、取消和缓冲区生命周期](docs/runtime.md)。

## 验证边界

[主库](src/lib.rt)、[动态分派接口](dispatch/src/lib.rt)、示例、测试和性能入口都开启 `#![total]` 和 `#![never_panics]`。构建脚本检查每个入口。可能等待系统调用、锁或外部事件的函数显式使用 `#[partial]`，保留无 panic 要求。循环等待的异步任务不承诺一定结束。

[任务契约](specs/Lib.antt)只允许从可达的 Pending 状态继续轮询。每个工作任务把 Future 和完成通知放入同一个 `PinBox`。[动态对象契约](specs/Job.antt)保存隐藏任务类型的有效状态条件，[分派证明](proofs/Job.antt)分别检查构造、固定地址下的动态调用和析构。分派层与主库均参与 theorem、typing 和最终 verdict 检查。

当前 Rattle 标准库的动态 Waker 克隆、唤醒和销毁契约允许 panic。nanio 使用线程局部的任务上下文和可跨线程的 `Signal`。自定义 Future 需要在返回 Pending 之前通过 `nanio::current()` 获取并保存信号，事件发生后调用 `signal.wake()`。传给 poll 的标准 Waker 是空操作，只依赖标准 Waker 的第三方 Future 可能一直等待。

验证结果依赖 [C 接口](src/ffi.rt) 的外部假设。构建会逐项检查生成的 `*.axioms`，保留 `*.verdict` 供复核。Rattle 的结论针对 MIR，并假设 C 代码、liburing、链接器和后端按约定工作。它不证明任务一定得到外部事件，也不保证任意调用者没有死锁、栈溢出或内存耗尽。

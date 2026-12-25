# nanio

nanio 是一个面向 x86-64 Linux 的 Rattle 异步运行时。工作线程各自调度任务、按需创建 io_uring 并处理完成事件。根任务和资源受限时的回退路径共用一个环，第一次使用时才启动独立的完成队列线程。任务调度、Future 轮询、同步原语、I/O 登记、取消和资源回收逻辑用 Rattle 实现。C 层负责 liburing、内核持有的缓冲区和少量 POSIX 调用。

[证明架构](docs/proof-architecture.md)从调用者可用的契约出发，说明如何跨越轮询、析构、动态分派、共享锁和内核请求保留证明。具体的调度策略见[运行时设计](docs/runtime.md)。

## 构建和验证

本项目使用 Guix 的 [chorong 频道](https://github.com/po1onius/cchanl)（测试版本 `a84d064`）提供的 `rattle@0.0-0.3237c14`，以及 liburing、GCC、Bash、GNU Make 和 Python 3。在配置好该频道的 Guix 上执行

```sh
guix shell -m manifest.scm -- make check
```

已有编译环境时可以直接执行 `make check`。脚本会从 Guix 定位缺少的 Rattle 和 liburing。Rattle 需要 x86-64-v3 处理器。建议使用 Linux 6.1 或更新版本。运行环境需要允许 io_uring 系统调用并支持 `IORING_FEAT_NODROP`。回环测试使用 IPv4 和 IPv6。容器的 seccomp 配置可能拒绝 io_uring，初始化失败会返回内核错误码。

| 命令 | 内容 |
| --- | --- |
| `make` | 编译并验证库，生成 `build/nanio.rti`、代码生成接口、目标文件、契约和定理 |
| `make check` | 验证库、原生与标准唤醒测试和两个示例，运行回归、互操作和故障注入测试 |
| `make proof-check` | 正式验证库、原生与标准唤醒测试入口，再在临时副本中检查故意引入的错误是否在预期的类型检查位置或证明目标被拒绝 |
| `make faults` | 用独立开发构建注入环唤醒和取消失败，再隐藏 `IORING_FEAT_EXT_ARG` 运行完整原生测试。持续拒绝异步取消的用例需要内核支持同步取消 |
| `make release` | 使用 `-O3 --whole-program` 做最终编译并执行回归和互操作测试 |
| `make stress` | 优化构建后重复运行 100 轮并发测试，再用独立 TCP 客户端互测 |
| `make sanitize` | 对 C 层启用 AddressSanitizer、泄漏检查和 UndefinedBehaviorSanitizer，使用快速 Rattle 构建 |
| `make dev` | 使用 `--unproved` 快速构建和运行测试，适合本地迭代 |
| `make bench` | 构建并运行与 Tokio 的性能对比，生成 `build/bench/results/report.md` |
| `make bench-compare BENCH_REV=efbf1e2` | 在同一台机器上交错运行指定基线、当前版和 Tokio，读取负载还会运行 Tokio 实验性 io_uring 版。结果在 `build/bench/compare/` |
| `make bench-check` | 用仓库内的测量记录检查统计和报告生成，只需要 Python 3.10 或更新版本 |
| `make clean` | 移除默认的 `build/` 目录，包括标准库验证缓存 |

首次验证会从固定校验和的 Rattle 源码包校验 Linux 模型和标准库，建议为构建目录预留至少 12 GiB。后续构建复用 `build/std/`。这些文件只用于构建。可通过 `RATTLE_THREADS` 调整验证并行度，默认值为 8。也可以设置 `RATTLE_LIB`、`RATTLE_SOURCE` 和 `LIBURING`，分别指向配套的 Rattle 标准库目录、源码归档和 liburing 安装前缀。

## 性能对比

[重构对照报告](bench/refactored/report.md)比较 `efbf1e2`、`7f56e32` 和 Tokio 1.55.0。28 种负载分别使用 1 和 4 个工作线程，每组交错测量 24 轮。按同轮吞吐比的中位数，四线程 `join` 提高 41.5%，`oneshot` 提高 27.0%，信号量降低 6.6%。单线程 `select` 降低 7.1%，批量 `spawn` 降低 6.1%。不同负载的波动范围见[配对统计](bench/README.md#证明架构重构对照)。

[测试方法与复跑命令](bench/README.md)说明了 CPU 分组、预热、统计口径和结果校验。仓库还保留[重构前的测量](bench/extended/report.md)、[`14df003` 到 `b2dfb7a` 的历史对照](bench/optimized/report.md)和[早期测量](bench/results/report.md)。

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

`JoinHandle<T>` 等待后得到 `nanio::Result<T>`。当任务本身返回 `Result<U>` 时，外层表示调度结果，内层表示业务结果，因此示例使用 `await??`。脚本默认使用 [示例的 AnTT 规则](examples/proofs/Lib.antt)。自带 `proofs/Lib.antt` 时，请把 `Rattle.nanio.specs` 中的 `ready` 规则集加入自己的 `default_tactic`。旧版直接调用 `ready` 引理的手写证明可改用 `async_ready`。

[回显服务](examples/echo.rt) 在回环地址上选择空闲端口并打印地址。运行 `NANIO_CLIENTS=4 make echo` 接收四个连接，默认接收一个。每个连接独立调度，单次读取超时为 30 秒。设置 `NANIO_LOG=1` 可在标准错误查看中文日志，包括线程启动与退出、任务入队与完成、I/O 编号、操作和返回值。

## 调度和组合

- `Runtime::new(n)` 使用 n 个工作线程和深度 256 的环。`Runtime::with_depth(n, depth)` 支持 1 至 256 个工作线程，环深度为 2 至 32768。内核可向上取整。深度是每个环的提交队列容量，可以同时等待更多请求。纯计算任务只使用启动时预留的共享环。所有工作线程都使用 I/O 时，最多需要 n + 1 个环。
- `block_on(future)` 在调用线程驱动根任务，可借用局部变量和使用非 `Send` 数据。运行时内嵌套 `block_on` 或阻塞式 `JoinHandle::join` 会返回 `Error::WouldBlock`。
- `Runtime::spawn`、`Handle::spawn` 和当前任务内的 `nanio::spawn` 把任务分配给工作线程。每个线程有独立的就绪队列，空闲线程可以窃取积压的任务。同一轮询中创建的第一个子任务优先在本线程运行。等待 I/O 的线程也会尝试窃取就绪任务。任务与输出需要满足 `Send + 'static`。每个任务只会同时被一个线程轮询，轮询中的多次唤醒会合并为一次重新入队。常用的异步操作按轮询共享协作预算，长计算仍应定期 `yield_now().await`。
- 需要在调用者的 `ensures` 中使用子任务的返回契约时，可用 `Runtime::spawn_tracked`、`Handle::spawn_tracked` 或 `nanio::spawn_tracked`。返回的 `TrackedJoinHandle<F>` 在类型里保留 Future，`join()` 和 `.await` 成功后能追溯到这次提交。用法见[可执行的契约示例](tests/contracts.rt)。普通 `spawn` 仍返回 `JoinHandle<T>`，方便把不同 Future 的句柄放进同一集合。
- `JoinHandle` 可直接等待，也可在运行时外调用 `join()`。丢弃句柄会分离任务。`abort()` 请求协作式取消，已经执行中的一次轮询可以先完成。等待已取消任务会得到 `Error::Cancelled`。运行时先销毁任务 Future 再通知等待者。
- `join(a,b)` 在同一任务内并发驱动两个 Future 并按原顺序返回结果。`select(a,b)` 返回先完成的 `Either::Left` 或 `Either::Right`，同时就绪时左侧优先，未完成的一侧被丢弃。`select`、`join` 和 `timeout` 在父 Future 内原位保存分支。分支体积也会计入父 Future，大对象宜放在堆上。
- `Runtime::metrics()` 给出工作线程数、任务数、就绪数和 `pending_io`。工作线程数为配置的原生工作线程数。任务数和就绪数包含标准唤醒任务。根任务单独运行。`pending_io` 包括已登记的定时器、暂存的提交和未回收完成事件的请求。各队列分开取样，活跃时不能把这些值当作同一时刻的原子快照。
- `shutdown()` 或丢弃运行时会拒绝新任务，取消等待中的任务和 I/O。在异步任务之外还会等待线程退出。任务内销毁运行时会发起关闭并分离线程，以免当前线程等待自己。不会强制中断正在执行的用户代码。

### 选择唤醒方式

原生 `block_on` 和 `spawn` 使用线程局部的任务上下文以及跨线程的 `Signal`。自定义 Future 在返回 Pending 前可用 `nanio::current()` 取得信号，事件发生后调用 `signal.wake()`。原生入口的 `Context` 使用空操作 Waker，只依赖标准 Waker 的 Future 在这里可能一直等待。

依赖 `cx.waker()` 的 Future 使用 `Runtime::block_on_std` 或 `spawn_std`。后者也可通过 `Handle` 和 `nanio::spawn_std` 调用，沿用 `JoinHandle` 和协作式取消。根任务仍在调用线程上运行。第一次提交标准任务后，运行时按需启动最多 n 个额外的兼容线程，共用根任务的 I/O 环。两类任务可以相互唤醒，`Signal::waker()` 可把信号转成标准 Waker。运行时不提供其他异步库的私有驱动或线程上下文。

当前 Rattle 标准库允许动态 Waker 的操作发生 panic。标准唤醒入口明确允许这一点。使用这些入口时，应用可以保留 `#![total]`，用 `#[partial]` 标记调用路径，并在构建时显式选择 `std`。例如 `bash tools/build.sh verify tests/standard.rt standard std`。参见[标准唤醒测试](tests/standard.rt)。

当初始 Future 满足可轮询条件时，`block_on_std` 也可在成功返回后使用它的完成契约。原生入口和组合子仍要求满足相应的无 panic 契约。

## 同步和 I/O

| 模块 | 主要接口 | 行为 |
| --- | --- | --- |
| `sync` | `Mutex::lock`、`RwLock::read/write`、对应的 `try_*` | 守卫析构时释放，互斥锁为队首预留，取消后转给下一位。排队写者优先于后来的读者 |
| `sync` | `Semaphore::acquire_many`、`add_permits`、`close` | 按 FIFO 为符合条件的连续等待者预留许可。守卫自动归还，取消会转交预留许可 |
| `sync` | `Notify::notified`、`notify_one`、`notify_waiters` | 无等待者时最多存一份单次通知。广播只覆盖已登记的等待者 |
| `sync::mpsc` | `channel(capacity)`、`send`、`recv`、`try_send`、`try_recv`、`close` | 容量为零会报错。依次给排队的发送者预留容量，取消会转交名额。关闭后可读完缓存，随后返回 `Ok(None)` |
| `sync::oneshot` | `channel()`、`send`、`try_recv`、直接等待接收端 | 至多成功领取一次。接收端释放时清除等待信号，后续发送者取回原值 |
| `time` | `sleep`、`sleep_ms`、`now`、`sleep_until`、`interval`、`timeout` | 单调时钟。首次 tick 立即到期，之后按原定周期递增。超时会丢弃内部 Future |
| `net` | `TcpListener::bind/accept`、`TcpStream::connect/read/read_exact/write/write_all/shutdown` | 支持 IPv4、IPv6 数字地址。监听端口 0 可配合 `local_port()`。shutdown 关闭写端 |
| `fs` | `File::open/create/create_new/open_read_write`、`read_at/write_at`、`read_exact_at/write_all_at`、`sync_data/sync_all` | 使用明确的偏移量，并发操作不共享文件游标 |
| `fs` | `read`、`write`、`rename`、`create_dir`、`remove_file`、`remove_dir` | 路径使用 UTF-8，拒绝内嵌 NUL。整文件读取会把内容放入内存 |

互斥锁和读写锁使用 `Box<T>` 固定数据地址，构造时可能多一次分配。读写锁在写入后首次读取时建立共享引用。连续写入可以复用原来的数据存储。

创建套接字、绑定、监听、地址查询、选项和最终关闭描述符使用短 POSIX 调用。连接、接受连接、关闭写端和文件操作使用 io_uring。TCP 发送先尝试一次非阻塞 `send`，发生背压后交给 io_uring。非空缓冲区的 TCP 接收都先经 io_uring 等待可读，再用非阻塞 `recv` 直接读入调用方缓冲区。单次数据操作上限为 256 KiB，读满和写全接口会处理短读写。

**读取取消。** 单次 `TcpStream::read` 只有在返回就绪的那次轮询中才消费流中的字节。若它在 `select` 中落选或因 `timeout` 被丢弃，尚未交付的字节仍可继续读取。`read_exact` 可以跨多次读取，取消时可能已经消费前缀并修改缓冲区。需要在取消后恢复进度时，使用 `read` 并由调用者保存已读长度。

需要跨越轮询的内核操作持有稳定的缓冲区和描述符引用。取消尚未提交的可读性请求时，C 层移除暂存项，生成带原请求编号的 `-ECANCELED` 完成记录。驱动取到这条记录后才回收登记。内核已接收的操作优先使用 `IORING_OP_ASYNC_CANCEL`。提交失败时由驱动在锁外尝试限时取消，待原始完成事件到达才回收资源。晚到的文件或套接字描述符会关闭。取消无法撤回已发生的网络传输或文件修改。给 `JoinHandle` 套超时只会停止等待，需要结束后台任务时应显式请求取消。

`File::read_at` 对单次读取给出取消契约。未完成就丢弃时，调用方的缓冲区保持原值。分段读满的接口可能已写入一部分。

工作线程按截止时间管理定时器。内核支持 `IORING_FEAT_EXT_ARG` 时，同一线程上的定时器和 I/O 共用 `io_uring_enter` 等待，只有单调时钟到达截止时间才正常返回。共享环以及缺少这一特性的内核使用 `IORING_OP_TIMEOUT`。详见[调度、取消和缓冲区生命周期](docs/runtime.md)。

## 验证边界

[主库](src/lib.rt)、[动态分派接口](dispatch/src/lib.rt)、示例、原生测试和性能入口使用 `#![total]` 和 `#![never_panics]` 作为默认契约。函数可通过 `#[partial]` 取消默认终止性要求，或用显式契约说明允许 panic 的条件。异步函数的 total 只约束每次轮询的终止性。定时器堆的上浮、插入和删除已经通过终止性检查，见[循环度量](proofs/Invariants.antt)。

[原生任务契约](specs/Progress.antt)记录从同一个初始 Future 到当前状态的关系。[分派证明](proofs/Job.antt)保留任务是否完成，[组合子证明](proofs/Combinators.antt)保留分支输出及取消语义。[同步原语和驱动](docs/proof-architecture.md)分别检查等待顺序、守卫归还、容量、请求归属、缓存预算与定时器堆序。标准唤醒任务采用单独的分派路径，保留允许 panic 的契约。两条路径都经过 theorem、typing 和最终 verdict 检查。

`make proof-check` 先做正式验证，再用 `--trial` 检查反例。故障注入使用独立的 `--unproved` 测试程序和链接器包装函数。两类测试各自检验契约和运行时行为，不能代替正式验证。

验证结果依赖 [C 接口](src/ffi.rt) 的外部假设。构建核对 17 个 C 符号和无 panic 要求，并逐字比较生成的 `*.axioms` 与[审查过的完整声明](ffi/assumptions.txt)，保留 `*.verdict` 供复核。Rattle 的结论针对 MIR，并假设 C 代码、liburing、链接器和后端按约定工作。验证范围不包括任意并发交错下的活性、内核一定交付事件、任意调用者没有死锁，以及栈或内存永不耗尽。

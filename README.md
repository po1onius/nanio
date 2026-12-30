# nanio

nanio 是一个面向 x86-64 Linux 的 Rattle 异步运行时。工作线程各自调度任务、按需创建 io_uring 并处理完成事件。根任务和资源受限时的回退路径共用一个环，第一次使用时才启动独立的完成队列线程。任务调度、Future 轮询、同步原语、I/O 登记、取消和资源回收逻辑用 Rattle 实现。C 层负责 liburing、内核持有的缓冲区和少量 POSIX 调用。

[证明架构](docs/proof-architecture.md)从调用者可用的契约出发，说明如何跨越轮询、析构、动态分派、共享锁和内核请求保留证明。具体的调度策略见[运行时设计](docs/runtime.md)。从旧版升级时请先看[公开接口迁移说明](docs/migration.md)，特别留意任务句柄的析构行为。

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

在 nanio 项目目录运行 `bash tools/build.sh verify examples/basic.rt basic` 和 `build/basic`。下面是[完整示例](examples/basic.rt)，成功时退出码为 0。

```rattle
#![total]
#![never_panics]
#![targets("x86_64-linux")]

use nanio::{Result, Runtime};
use nanio::time::{Duration, sleep};
use nanio::task::{spawn, yield_now};

#[partial]
async fn work() -> Result<u8> {
    yield_now().await;
    sleep(Duration::from_millis(10)).await?;
    Ok(42)
}

#[partial]
#[unconfined]
fn main() -> u8 {
    let result = Runtime::new(2).and_then(|rt| {
        rt.run(async {
            let job = spawn(work())?;
            job.await?
        })
    });
    match result {
        Ok(42) => 0,
        _ => {
            let _ = writeln!(std::io::stderr(), "调度验证失败 {result:?}");
            1
        }
    }
}
```

`Runtime::run` 在当前线程驱动返回 `nanio::Result<T>` 的根任务，直接返回一层 `Result<T>`。普通 Future 或需要区分根任务错误与运行时错误时用 `block_on`，返回 `Result<F::Output>`。两者都允许借用局部变量和使用非 `Send` 数据。

`spawn(work())?` 提交子任务。`job.await` 的外层结果表示任务是否交付，内层是 `work()` 的结果。示例以 `job.await?` 返回内层结果。若要继续使用成功值，可写 `let value = job.await.flatten()?;`。Rattle 的 `flatten()` 只合并相同错误类型的两层结果。

脚本默认使用[示例的 AnTT 规则](examples/proofs/Lib.antt)。自带 `proofs/Lib.antt` 时，请把 `Rattle.nanio.specs` 中的 `ready` 规则集加入自己的 `default_tactic`。

[回显服务](examples/echo.rt) 监听回环地址上的空闲端口并打印地址。运行 `NANIO_CLIENTS=4 make echo` 接收四个连接，默认接收一个。每个连接独立调度，单次读取超时为 30 秒。设置 `NANIO_LOG=1` 可在标准错误查看线程启动与退出、任务入队与取消、通道预留和 I/O 完成等中文日志。

## 运行时和任务

`Runtime::new(n)` 启动 n 个工作线程，默认环深度为 256。可用 `Runtime::builder(4).ring_depth(128).compat_workers(2).build()?` 配置环深度和标准唤醒线程上限。两种线程数各支持 1 至 256，环深度支持 2 至 32768，内核可向上取整。深度约束每个环的提交队列容量，可以同时等待更多请求。所有工作线程都使用 I/O 时最多需要 n + 1 个环。

`Runtime::spawn`、`Handle::spawn` 和 `task::spawn` 提交需要 `Send + 'static` 的任务，输出也需要满足同样的约束。`rt.handle()` 可跨线程传递，运行时关闭后提交返回 `Error::Closed`。任务内用 `Handle::current()?` 取得当前运行时句柄。相同的三个入口也提供 `spawn_tracked`，其 `task::TrackedJoinHandle<F>` 保留子任务的返回契约，见[契约测试](tests/contracts.rt)。普通 `task::JoinHandle<T>` 只保留输出类型，方便组成集合。

**丢弃仍在运行的任务句柄会请求取消。** 需要在后台独立执行时，显式调用 `job.detach()`。取消是协作式的，已经执行中的一次轮询仍可能成功完成。运行时先析构任务 Future，再通知等待者。

| 目的 | 调用 | 行为 |
| --- | --- | --- |
| 等待结果 | `job.await` | 消耗句柄。取消时得到 `Error::Cancelled` |
| 试取结果 | `job.try_join()` | 借用可变句柄。未完成时返回 `Error::WouldBlock` |
| 在同步线程等待 | `job.blocking_join()` | 借用可变句柄。在任务中返回 `Error::BlockingInRuntime`，仍可异步等待 |
| 限时等待并保留任务 | `timeout(d, &mut job).await` | 超时后仍持有句柄，可继续等待、取消或分离 |
| 限时等待并放弃任务 | `timeout(d, job).await` | 超时后丢弃句柄并请求取消，不等待清理完成 |
| 请求取消 | `job.abort()` | 返回是否接受请求，最终状态以领取结果为准 |
| 等待取消结束 | `job.abort_and_wait().await?` | 借用可变句柄。任务被取消时返回 `None`，已经完成时返回 `Some(value)` |

每个句柄只能成功领取一次。领取后再试取会得到 `Error::Consumed`。`run`、`block_on` 和 `compat::block_on` 在任务中嵌套调用也返回 `Error::BlockingInRuntime`。

### 组合与调度

- `task::join(a, b)` 在同一任务内并发驱动两个 Future，按输入顺序返回结果。
- `task::select(a, b)` 返回先就绪的 `Either::Left` 或 `Either::Right`，同时丢弃另一个分支。同一线程上连续创建的选择交替从左右两侧开始，每个选择固定自己的顺序。跨任务或跨线程时不保证严格公平。需要每次先检查左侧时使用 `task::select_biased(a, b)`。
- `select`、`join` 和 `timeout` 都原位保存分支。分支体积会计入父 Future，大对象宜放在堆上。
- 原生工作线程各有就绪队列，空闲线程可以窃取积压任务。同一轮询中创建的第一个子任务优先在本线程运行。每个任务同一时间只有一个线程轮询，轮询中的多次唤醒合并为一次重新入队。常用异步操作共享协作预算，长计算仍应定期 `task::yield_now().await;`。在 nanio 任务之外轮询它会让出当前系统线程并返回。
- `rt.metrics()` 报告配置的原生线程数 `workers`、已启动的标准线程数 `compat_workers`、任务数 `tasks`、就绪数 `ready` 和 `pending_io`。任务数和就绪数包含标准任务，根任务单独运行。待处理 I/O 包含已登记的定时器、暂存提交和未回收完成事件。各队列分开取样，活跃时不能当作原子快照。
- `rt.shutdown()` 或丢弃运行时会拒绝新任务，取消等待中的任务和 I/O，包括已经分离的任务。在任务之外还会等待线程退出。在任务内关闭会分离线程，避免当前线程等待自己。运行时无法强制中断正在执行的用户代码。

### 选择唤醒方式

原生入口适用于 nanio 操作和遵守原生唤醒约定的 Future。自定义 Future 在返回 Pending 前可用 `task::Signal::current()?` 取得信号，事件发生后调用 `signal.wake()`。原生的 `Context` 使用空操作 Waker，完全依赖 `cx.waker()` 的 Future 在这里可能一直等待。

**依赖标准 Waker 的 Future 使用 `nanio::compat`。** 用 `compat::block_on(&rt, future)` 在当前线程驱动根任务，用 `compat::spawn_on(&handle, future)` 提交到指定运行时，用 `compat::spawn(future)` 提交到当前运行时。标准任务按需启动独立线程，默认上限等于原生线程数，共用根任务的 I/O 环。子任务选择哪种唤醒方式由提交入口决定。两种任务共用 `JoinHandle`，可以互相等待。`compat::waker(&signal)` 把原生信号转换为标准 Waker。运行时不提供其他异步库的私有驱动或线程上下文。

当前 Rattle 标准库允许动态 Waker 的操作发生 panic。兼容入口显式保留这个条件。应用可以保留 `#![total]`，用 `#[partial]` 标记调用路径，并在构建时选择 `std`，例如 `bash tools/build.sh verify tests/standard.rt standard std`。原生入口和组合子仍要求相应的无 panic 契约。见[标准唤醒测试](tests/standard.rt)。

## 同步和 I/O

| 模块 | 主要接口 | 行为 |
| --- | --- | --- |
| `sync` | `Mutex::lock`、`RwLock::read/write`、对应的 `try_*` | 守卫析构时释放，互斥锁为队首预留，取消后转给下一位。排队写者优先于后来的读者 |
| `sync` | `Semaphore::acquire_many`、`add_permits`、`close` | 按 FIFO 为符合条件的连续等待者预留许可。守卫自动归还，取消会转交预留许可 |
| `sync` | `Notify::notified`、`notify_one`、`notify_waiters` | 无排队者时最多存一份单次通知。广播覆盖已创建但还没开始轮询的等待对象 |
| `sync::mpsc` | `channel(capacity)`、`send`、`recv`、`reserve`、对应的 `try_*`、`close` | 容量为零会报错。依次给排队的发送者预留容量，取消会转交名额。关闭后可读完缓存，随后返回 `Ok(None)` |
| `sync::oneshot` | `channel()`、`send`、`try_recv`、直接等待接收端 | 至多成功领取一次。接收端释放时清除等待信号，后续发送返回带原值的 `SendError<T>` |
| `time` | `Instant::now`、`sleep`、`sleep_until`、`interval`、`timeout`、`timeout_at` | 单调时钟。首次 tick 立即到期，之后按原定周期递增。超时会丢弃内部 Future |
| `net` | `TcpListener::bind/accept`、`TcpStream::connect/read/read_exact/write/write_all/shutdown_write` | 用 `SocketAddr` 表示 IPv4 和 IPv6 地址。`local_addr()` 和 `peer_addr()` 返回完整地址 |
| `fs` | `File::open/create/create_new/open_read_write`、`read_at/write_at`、`read_exact_at/write_all_at`、`sync_data/sync_all` | 使用明确的偏移量，并发操作不共享文件游标 |
| `fs` | `read`、`write`、`rename`、`create_dir`、`remove_file`、`remove_dir` | 路径使用 UTF-8，拒绝内嵌 NUL。整文件读取会把内容放入内存 |

**发送与取消。** 两类通道的发送错误都是 `sync::SendError<T>`，含 `error` 和 `value`。它与 `nanio::Error` 都实现了 `std::error::Error`，打印错误时不输出消息内容。在返回 `nanio::Result` 的函数里，`tx.send(value).await?` 会将错误转换为 `nanio::Error`，放弃原值。需要重试时匹配 `Err(failed)` 取回 `failed.value`。取消正在等待的发送 Future 时，它持有的值也会被丢弃。要在等待超时后保留消息，先用 `timeout(d, tx.reserve()).await` 等待名额，成功后再用 `permit.send(value)` 同步入队。丢弃许可会转交名额，接收端关闭则撤销未使用的许可。见[通道测试](tests/primitives.rt)。

**单调时钟。** `Duration` 表示时长，`Instant` 表示时刻。用 `Instant::now()?.checked_add(d)` 计算截止时刻，溢出返回 `None`。`elapsed()` 和 `duration_since(earlier)` 得到时长，反向相减按零处理。`interval` 拒绝零周期和首个周期就会溢出的输入。`timeout` 和 `timeout_at` 先轮询内部 Future，再检查定时器。同时就绪时内部结果优先，单次轮询期间不会被强制打断。

**套接字地址。** `TcpListener::bind("127.0.0.1:0".parse()?)?` 由系统分配端口，`listener.local_addr()?` 可直接传给 `TcpStream::connect`。IPv6 写为 `"[::1]:0"`。地址使用 Rattle 标准库的 `std::net::SocketAddr`，解析失败可通过 `?` 转为 `Error::InvalidInput`。不做 DNS 查询。`shutdown_write().await` 只关闭写端，仍能读取对端数据。

互斥锁和读写锁使用 `Box<T>` 固定数据地址，构造时可能多一次分配。读写锁在写入后首次读取时建立共享引用。连续写入可以复用原来的数据存储。

创建套接字、绑定、监听、地址查询、选项和最终关闭描述符使用短 POSIX 调用。连接、接受连接、关闭写端和文件操作使用 io_uring。TCP 发送先尝试一次非阻塞 `send`，发生背压后交给 io_uring。非空缓冲区的 TCP 接收都先经 io_uring 等待可读，再用非阻塞 `recv` 直接读入调用方缓冲区。单次数据操作上限为 256 KiB，读满和写全接口会处理短读写。

**读取取消。** 单次 `TcpStream::read` 只有在返回就绪的那次轮询中才消费流中的字节。若它在 `select` 中落选或因 `timeout` 被丢弃，尚未交付的字节仍可继续读取。`read_exact` 可以跨多次读取，取消时可能已经消费前缀并修改缓冲区。需要在取消后恢复进度时，使用 `read` 并由调用者保存已读长度。

需要跨越轮询的内核操作持有稳定的缓冲区和描述符引用。取消尚未提交的可读性请求时，C 层移除暂存项，生成带原请求编号的 `-ECANCELED` 完成记录。驱动取到这条记录后才回收登记。内核已接收的操作优先使用 `IORING_OP_ASYNC_CANCEL`。提交失败时由驱动在锁外尝试限时取消，待原始完成事件到达才回收资源。晚到的文件或套接字描述符会关闭。取消无法撤回已发生的网络传输或文件修改。

`File::read_at` 对单次读取给出取消契约。未完成就丢弃时，调用方的缓冲区保持原值。分段读满的接口可能已写入一部分。

工作线程按截止时间管理定时器。内核支持 `IORING_FEAT_EXT_ARG` 时，同一线程上的定时器和 I/O 共用 `io_uring_enter` 等待，只有单调时钟到达截止时间才正常返回。共享环以及缺少这一特性的内核使用 `IORING_OP_TIMEOUT`。详见[调度、取消和缓冲区生命周期](docs/runtime.md)。

## 验证边界

[主库](src/lib.rt)、[动态分派接口](dispatch/src/lib.rt)、示例、原生测试和性能入口使用 `#![total]` 和 `#![never_panics]` 作为默认契约。函数可通过 `#[partial]` 取消默认终止性要求，或用显式契约说明允许 panic 的条件。异步函数的 total 只约束每次轮询的终止性。定时器堆的上浮、插入和删除已经通过终止性检查，见[循环度量](proofs/Invariants.antt)。

[原生任务契约](specs/Progress.antt)记录从同一个初始 Future 到当前状态的关系。[分派证明](proofs/Job.antt)保留任务是否完成，[组合子证明](proofs/Combinators.antt)保留分支输出及取消语义。[同步原语和驱动](docs/proof-architecture.md)分别检查等待顺序、守卫归还、容量、请求归属、缓存预算与定时器堆序。标准唤醒任务采用单独的分派路径，保留允许 panic 的契约。两条路径都经过 theorem、typing 和最终 verdict 检查。

`make proof-check` 先做正式验证，再检查错误调用的类型诊断和 `--trial` 的证明反例。故障注入使用独立的 `--unproved` 测试程序和链接器包装函数。两类测试各自检验契约和运行时行为，不能代替正式验证。

验证结果依赖 [C 接口](src/ffi.rt) 的外部假设。构建核对 17 个 C 符号和无 panic 要求，并逐字比较生成的 `*.axioms` 与[审查过的完整声明](ffi/assumptions.txt)，保留 `*.verdict` 供复核。Rattle 的结论针对 MIR，并假设 C 代码、liburing、链接器和后端按约定工作。验证范围不包括任意并发交错下的活性、内核一定交付事件、任意调用者没有死锁，以及栈或内存永不耗尽。

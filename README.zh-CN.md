<p align="center">
  <img src="docs/assets/nanio.png" alt="nanio 标志" width="160" height="160">
</p>

<h1 align="center">nanio</h1>

<p align="center"><strong>基于 io_uring 的 Linux 异步运行时，使用 Rattle 编写。</strong></p>

<p align="center">
  <a href="https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56"><img alt="Rattle 3237c14" src="https://img.shields.io/badge/Rattle-3237c14-5447ad"></a>
  <a href="#快速上手"><img alt="Linux x86-64-v3" src="https://img.shields.io/badge/Linux-x86--64--v3-263750"></a>
  <a href="docs/runtime.md"><img alt="I/O via io_uring" src="https://img.shields.io/badge/I%2FO-io__uring-007769"></a>
</p>

<p align="center">
  <a href="README.md">English</a> · 简体中文
</p>

<p align="center">
  <a href="#快速上手">快速上手</a> ·
  <a href="docs/api.md">API 指南</a> ·
  <a href="examples/echo.rt">TCP 示例</a> ·
  <a href="#性能测试">性能测试</a> ·
  <a href="docs/proof-architecture.md">证明架构</a>
</p>

nanio 让你在 Rattle 中使用异步任务、定时器、TCP 连接和文件操作。根 Future 可以借用局部数据，子任务可以跨线程执行，调用方还能在取回结果时使用子任务的返回契约。

- **任务所有权**。丢弃仍在运行的任务句柄会请求取消。调用 `detach()` 让任务在后台继续运行。
- **协作调度**。工作线程通过本地队列和任务窃取分配工作，按需创建独立的 io_uring。根任务和回退路径使用共享环。
- **背压控制**。有界通道允许先预留容量，再交出消息。锁、信号量和通知都处理等待者取消的情况。
- **契约验证**。Rattle 检查轮询、取消、结果交付和资源所有权等性质。[证明指南](docs/proof-architecture.md)说明应用可以依赖哪些结论。

## 快速上手

需要 x86-64-v3 处理器和允许使用 io_uring、支持 `IORING_FEAT_NODROP` 的 Linux 系统，推荐 Linux 6.1 或更新版本。测试使用 IPv4 和 IPv6 回环地址。容器的系统调用过滤规则可能阻止 io_uring 初始化。

安装 [Bazelisk](https://github.com/bazelbuild/bazelisk) 并将命令命名为 `bazel`，也可以直接使用 Bazel 9.3.1。还需要 C 工具链和 liburing 开发文件（使用 2.15 测试）。

将 [Rattle 3237c14](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56) 检出到 nanio 的同级目录，按 [Rattle 自举说明](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/README.md#building-from-source) 构建编译器。请保留包括 `antt/` 和 `x86-model/` 在内的完整仓库。[Bazel 模块](MODULE.bazel) 默认使用 `../rattle/rattle/build/rattle`。

在 nanio 根目录构建两个示例并运行调度检查。

```sh
bazel build //examples:basic //examples:echo
bazel run //examples:basic
```

若 Rattle 位于其他目录，在 `build` 或 `run` 后添加 `--override_module=rattle=/path/to/rattle/rattle`。首次构建会下载 Bazel 依赖，包括链接 C 接口所需的 Rust 工具链，并验证 Rattle 标准库。两个示例都会核对[已审查的 C 声明](ffi/assumptions.txt)。

[完整示例](examples/basic.rt)启动两个工作线程，子任务返回 42 时程序以状态码 0 退出。设置 `NANIO_LOG=1` 可在标准错误中查看英文调度与 I/O 日志。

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

根任务等待子任务。`job.await?` 检查任务是否成功交付，再返回子任务自己的 `Result`。`Runtime::run` 将根任务和运行时的错误合并为一层。

```rattle
let result = Runtime::new(2).and_then(|rt| {
    rt.run(async {
        let job = spawn(work())?;
        job.await?
    })
});
```

要体验网络示例，运行 `NANIO_CLIENTS=4 bazel run //examples:echo`。[回显服务](examples/echo.rt)会打印回环地址，接收四个连接，并对每次读取设置 30 秒超时。

> [!IMPORTANT]
> 原生任务使用 `task::Signal`，其 `Context` 中的 Waker 为空操作。依赖 `cx.waker()` 的 Future 需要使用 [`nanio::compat`](docs/api.md#wakers) 和 `std` 构建配置。

## 性能测试

[30 种负载](bench/README.md) · [完整报告](bench/results/report.md) · [P99 延迟](bench/results/latency.svg) · [CPU 开销](bench/results/cpu.svg) · [内存占用](bench/results/memory.svg) · [逐轮数据](bench/results/rounds.csv)

在运行 Linux 7.3.9 的 Intel Core Ultra 7 265 上，nanio 与常规 Tokio 1.55.0 分别使用 1 和 4 个工作线程，每组配对测量 18 轮。四线程下，nanio 的有界 MPSC 吞吐为 Tokio 的 **5.45 倍**，32 连接的 4 KiB 回显为 **1.18 倍**。单连接 64 B 回显为 **0.97 倍**，重计算通道负载为 **0.82 倍**。

![单线程与四线程下 nanio 相对 Tokio 的吞吐倍数。圆点为配对中位数，须线为四分位区间。](bench/results/throughput.svg)

图中每个倍数都先按同一轮的两组数据相除，大于 1 表示 nanio 的吞吐更高。文件读取使用热页缓存，TCP 使用回环网络。[文件读取结果](bench/results/report.md#warm-page-cache)还单独列出 Tokio 实验性 io_uring 后端的数据。可用 `make bench` 在自己的机器上复测。

## 开发

[Make 目标](Makefile) 使用独立的 Rattle 编译器和预编译标准库。所需路径和工具见[应用构建说明](docs/api.md#building-an-application)。

| 命令 | 用途 |
| --- | --- |
| `make` | 构建并验证库 |
| `make check` | 验证并运行原生、标准唤醒、互操作和故障注入测试 |
| `make proof-check` | 检查指定的错误程序与证明反例能否被拒绝 |
| `make dev` / `make release` | 使用跳过证明的快速构建或经过验证的优化构建运行测试 |
| `make stress` / `make sanitize` | 运行 100 轮压力测试，或用 ASan 和 UBSan 检查 C 层 |
| `make bench-check` | 使用 Python 3.10 或更新版本重建并验证仓库中的性能报告 |

## 文档

- [API 指南](docs/api.md)介绍任务、超时、通道、TCP 和文件。
- [迁移指南](docs/migration.md)列出已移除的接口和行为变化。
- [运行时设计](docs/runtime.md)介绍调度、取消和内核缓冲区的生命周期。
- [证明架构](docs/proof-architecture.md)说明应用契约与实现的关系。
- [性能测试方法](bench/README.md)列出负载、CPU 分配和复跑命令。

Rattle 在 MIR 层检查契约。构建会对照[审查清单](ffi/assumptions.txt)核对 17 个外部 C 声明。验证依赖 C 层、liburing、内核和编译器后端按约定工作。证明范围不包括全局活性和无死锁保证。详见[验证边界](docs/proof-architecture.md#verification-boundary)与 [Rattle 示例来源](docs/licenses/Rattle.md)。

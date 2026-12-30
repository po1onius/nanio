# 公开接口迁移

这次更新移除了旧入口。建议先检查丢弃句柄、广播通知和分支顺序。这三种代码即使能编译，执行结果也可能改变。

## 先检查行为

| 场景 | 新约定 | 迁移方法 |
| --- | --- | --- |
| 提交任务后立刻丢弃句柄 | 会请求协作取消 | 后台任务显式写成 `spawn(work())?.detach();`。需要结果时保留句柄 |
| 把任务传给 `timeout` 或放进竞争分支 | 按值传入的句柄会随落选分支析构 | 只想停止等待时传入 `&mut job`。需要确认取消结束时再调用 `job.abort_and_wait().await?` |
| 两个分支都能立即完成 | 同一线程创建的 `select` 轮换首选分支 | 有优先级或要求先轮询左侧时用 `select_biased` |
| 先构造 `note.notified()`，再广播，最后等待 | 等待对象会收到这次广播 | 需要等待下一次广播时，在本次广播后再创建等待对象 |
| 通道发送失败 | `sync::SendError<T>` 同时保存 `error` 和 `value` | 需要原值时匹配 `Err(failed)`，直接使用 `?` 转换为 `nanio::Error` 会放弃原值 |
| 异步发送尚未完成就被取消 | 传入发送 Future 的值随之析构 | 先等待 `tx.reserve()`，成功后再调用 `permit.send(value)`。关闭后许可也会失效，发送返回原值 |

参见[句柄测试](../tests/ownership.rt)、[通道与广播测试](../tests/primitives.rt)和[选择顺序测试](../tests/scheduling.rt)。

## 替换调用

| 原调用 | 当前调用 |
| --- | --- |
| `Runtime::with_depth(n, d)` | `Runtime::builder(n).ring_depth(d).build()` |
| `rt.block_on(f)`，其中 `f` 返回 `nanio::Result<T>` | 需要一层错误时用 `rt.run(f)`，区分两层错误时仍用 `rt.block_on(f)` |
| 根模块的 `spawn`、`spawn_tracked`、`join`、`select`、`Either`、`JoinHandle` 等 | 从 `nanio::task` 导入。原生 `Runtime` 和 `Handle` 仍支持方法调用 |
| `nanio::current()` | `task::Signal::current()`。只需要运行时句柄时用 `Handle::current()` |
| `yield_now().await?` | `task::yield_now().await`，输出为 `()` |
| `job.join()` | `job.blocking_join()`，持有变量时需要 `let mut job`。在任务里用 `job.await` |
| 任务中阻塞等待返回 `Error::WouldBlock` | 返回 `Error::BlockingInRuntime`。非阻塞操作暂时无法完成时仍返回 `Error::WouldBlock` |
| `rt.block_on_std(f)` | `compat::block_on(&rt, f)` |
| `rt.spawn_std(f)`、`handle.spawn_std(f)` | `compat::spawn_on(&rt.handle(), f)`、`compat::spawn_on(&handle, f)` |
| `nanio::spawn_std(f)`、`signal.waker()` | `compat::spawn(f)`、`compat::waker(&signal)` |
| `time::now()?` | `time::Instant::now()?`。与起点相减用 `at.duration_since(start)` |
| `sleep_ms(n)` | `sleep(Duration::from_millis(n))` |
| `sleep_until(duration)`，`tick()` 返回时长 | 用 `Instant` 表示截止时刻和 tick 的计划时刻。延迟时长仍使用 `Duration` |
| `TcpListener::bind(ip, port)`、`TcpStream::connect(ip, port)` | 传入 `SocketAddr`。例如 `TcpListener::bind("127.0.0.1:0".parse()?)?` 或 `TcpStream::connect(listener.local_addr()?).await?` |
| `local_port()?`、`peer_port()?` | `local_addr()?.port()`、`peer_addr()?.port()` |
| `stream.shutdown().await` | `stream.shutdown_write().await`，运行时的 `rt.shutdown()` 不变 |

原生入口沿用 Rattle 无 panic 契约。使用标准 Waker 的 Future 要从 `nanio::compat` 进入，并在构建应用时选择 `std`。参见[构建方法和唤醒约定](../README.md#选择唤醒方式)。

use super::{Size, consume};
use std::io;
use std::sync::Arc;
use std::time::Duration;
use tokio::net::TcpListener;
use tokio::sync::{Notify, RwLock, Semaphore, mpsc, oneshot};
use tokio::task::yield_now;
use tokio::time::{sleep, timeout};

fn work(mut n: u64, rounds: usize) -> u64 {
    for _ in 0..rounds {
        n = n.rotate_left(7).wrapping_add(n).wrapping_add(1);
    }
    n
}

async fn calculate(
    tx: mpsc::Sender<u64>,
    base: u64,
    iters: usize,
    rounds: usize,
) -> io::Result<()> {
    for i in 0..iters {
        tx.send(work(base.wrapping_add(i as u64), rounds))
            .await
            .map_err(io::Error::other)?;
    }
    Ok(())
}

pub(super) async fn channel(size: Size, rounds: usize) -> io::Result<u64> {
    let listener = Arc::new(TcpListener::bind("127.0.0.1:0").await?);
    let (tx, rx) = mpsc::channel(64);
    let reader = tokio::spawn(consume(rx, size.lanes * size.iters));
    let mut writers = Vec::with_capacity(size.lanes);
    for id in 0..size.lanes {
        let idle = listener.clone();
        let sender = tx.clone();
        let base = (id as u64).wrapping_mul(size.iters as u64).wrapping_add(1);
        writers.push(tokio::spawn(async move {
            tokio::select! {
                biased;
                done = calculate(sender, base, size.iters, rounds) => done,
                _ = idle.accept() => Err(io::Error::other("Unexpected connection")),
            }
        }));
    }
    drop(tx);
    for job in writers {
        job.await??;
    }
    reader.await?
}

pub(super) async fn rwlock(size: Size) -> io::Result<u64> {
    let lock = Arc::new(RwLock::new(0u64));
    let mut jobs = Vec::with_capacity(size.lanes);
    for _ in 0..size.lanes {
        let shared = lock.clone();
        jobs.push(tokio::spawn(async move {
            let mut seen = 0;
            for i in 0..size.iters {
                if i & 7 == 0 {
                    let mut guard = shared.write().await;
                    *guard = guard.wrapping_add(1);
                } else {
                    let value = *shared.read().await;
                    if value < seen {
                        return Err(io::Error::other("Counter moved backwards"));
                    }
                    seen = value;
                }
            }
            Ok(())
        }));
    }
    for job in jobs {
        job.await??;
    }
    if *lock.read().await != (size.iters.div_ceil(8) * size.lanes) as u64 {
        return Err(io::Error::other("Write count mismatch"));
    }
    Ok((size.lanes * size.iters) as u64)
}

pub(super) async fn semaphore(size: Size) -> io::Result<u64> {
    let gate = Arc::new(Semaphore::new(4));
    let mut jobs = Vec::with_capacity(size.lanes);
    for id in 0..size.lanes {
        let shared = gate.clone();
        jobs.push(tokio::spawn(async move {
            for i in 0..size.iters {
                let _guard = shared
                    .acquire_many((id & 3) as u32 + 1)
                    .await
                    .map_err(io::Error::other)?;
                if i & 31 == 0 {
                    yield_now().await;
                }
            }
            Ok::<(), io::Error>(())
        }));
    }
    for job in jobs {
        job.await??;
    }
    if gate.available_permits() != 4 {
        return Err(io::Error::other("Permits were not returned"));
    }
    Ok((size.lanes * size.iters) as u64)
}

async fn combine(case: &'static str, iters: usize) -> io::Result<u64> {
    let mut count = 0;
    for i in 0..iters {
        match case {
            "oneshot" => {
                let (tx, rx) = oneshot::channel();
                tx.send(i)
                    .map_err(|_| io::Error::other("Receiver closed"))?;
                if rx.await.map_err(io::Error::other)? != i {
                    return Err(io::Error::other("Incorrect oneshot result"));
                }
            }
            "select" => {
                tokio::select! {
                    biased;
                    _ = sleep(Duration::from_secs(60)) => return Err(io::Error::other("Unexpected timeout")),
                    n = async move { i } => if n != i { return Err(io::Error::other("Incorrect select result")); },
                }
            }
            "join" => {
                let ((), number) = tokio::join!(biased; yield_now(), async move { i });
                if number != i {
                    return Err(io::Error::other("Incorrect join result"));
                }
            }
            "timeout" => timeout(Duration::from_secs(60), yield_now())
                .await
                .map_err(io::Error::other)?,
            _ => return Err(io::Error::other("Unknown combinator")),
        }
        count += 1;
    }
    Ok(count)
}

pub(super) async fn combinations(case: &'static str, size: Size) -> io::Result<u64> {
    let mut jobs = Vec::with_capacity(size.lanes);
    for _ in 0..size.lanes {
        jobs.push(tokio::spawn(combine(case, size.iters)));
    }
    let mut total = 0;
    for job in jobs {
        total += job.await??;
    }
    Ok(total)
}

pub(super) async fn notify(iters: usize) -> io::Result<u64> {
    let request = Arc::new(Notify::new());
    let reply = Arc::new(Notify::new());
    let incoming = request.clone();
    let outgoing = reply.clone();
    let server = tokio::spawn(async move {
        for _ in 0..iters {
            incoming.notified().await;
            outgoing.notify_one();
        }
    });
    let client = tokio::spawn(async move {
        let mut count = 0u64;
        for _ in 0..iters {
            request.notify_one();
            reply.notified().await;
            count = count.wrapping_add(1);
        }
        count
    });
    let count = client.await?;
    server.await?;
    Ok(count)
}

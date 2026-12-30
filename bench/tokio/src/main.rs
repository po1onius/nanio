mod mixed;

use std::env;
use std::io::{self, Write};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant};
use tokio::fs::{File, OpenOptions};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::runtime::{Builder, Runtime};
use tokio::sync::{Mutex, Semaphore, mpsc};
use tokio::task::yield_now;

#[derive(Clone, Copy)]
struct Size {
    lanes: usize,
    iters: usize,
    bytes: usize,
}

fn number(key: &str) -> io::Result<usize> {
    env::var(key)
        .ok()
        .and_then(|x| x.parse().ok())
        .filter(|&x| x > 0)
        .ok_or_else(|| io::Error::other(format!("Invalid parameter {key}")))
}

async fn spawning(size: Size) -> io::Result<u64> {
    let mut sum = 0u64;
    for _ in 0..size.iters {
        let mut jobs = Vec::with_capacity(size.lanes);
        for i in 0..size.lanes {
            jobs.push(tokio::spawn(async move { (i as u64).wrapping_add(1) }));
        }
        for job in jobs {
            sum = sum.wrapping_add(job.await?);
        }
    }
    Ok(sum)
}

async fn chain(iters: usize) -> io::Result<u64> {
    let mut sum = 0u64;
    for i in 0..iters {
        let job = tokio::spawn(async move { (i as u64).wrapping_add(1) });
        sum = sum.wrapping_add(job.await?);
    }
    Ok(sum)
}

async fn yielding(iters: usize) -> io::Result<u64> {
    let mut count = 0u64;
    for _ in 0..iters {
        yield_now().await;
        count = count.wrapping_add(1);
    }
    Ok(count)
}

async fn yields(size: Size) -> io::Result<u64> {
    let mut jobs = Vec::with_capacity(size.lanes);
    for _ in 0..size.lanes {
        jobs.push(tokio::spawn(yielding(size.iters)));
    }
    let mut sum = 0u64;
    for job in jobs {
        sum = sum.wrapping_add(job.await??);
    }
    Ok(sum)
}

async fn increment(lock: Arc<Mutex<u64>>, iters: usize) {
    for i in 0..iters {
        {
            let mut guard = lock.lock().await;
            *guard = guard.wrapping_add(1);
        }
        if i & 63 == 63 {
            yield_now().await;
        }
    }
}

async fn mutex(size: Size) -> io::Result<u64> {
    let lock = Arc::new(Mutex::new(0u64));
    let mut jobs = Vec::with_capacity(size.lanes);
    for _ in 0..size.lanes {
        jobs.push(tokio::spawn(increment(lock.clone(), size.iters)));
    }
    for job in jobs {
        job.await?;
    }
    Ok(*lock.lock().await)
}

async fn produce(tx: mpsc::Sender<u64>, base: u64, iters: usize, reserve: bool) -> io::Result<()> {
    for i in 0..iters {
        let value = base.wrapping_add(i as u64);
        if reserve {
            tx.reserve().await.map_err(io::Error::other)?.send(value);
        } else {
            tx.send(value).await.map_err(io::Error::other)?;
        }
    }
    Ok(())
}

async fn consume(mut rx: mpsc::Receiver<u64>, expected: usize) -> io::Result<u64> {
    let mut sum = 0u64;
    let mut count = 0usize;
    while let Some(value) = rx.recv().await {
        sum = sum.wrapping_add(value);
        count = count.wrapping_add(1);
    }
    if count != expected {
        return Err(io::Error::other("Message count mismatch"));
    }
    Ok(sum)
}

async fn channel(size: Size, reserve: bool) -> io::Result<u64> {
    let (tx, rx) = mpsc::channel(64);
    let reader = tokio::spawn(consume(rx, size.lanes * size.iters));
    let mut writers = Vec::with_capacity(size.lanes);
    for id in 0..size.lanes {
        let base = (id as u64).wrapping_mul(size.iters as u64).wrapping_add(1);
        writers.push(tokio::spawn(produce(tx.clone(), base, size.iters, reserve)));
    }
    drop(tx);
    for job in writers {
        job.await??;
    }
    reader.await?
}

async fn reply(mut rx: mpsc::Receiver<u64>, tx: mpsc::Sender<u64>) -> io::Result<()> {
    while let Some(value) = rx.recv().await {
        tx.send(value).await.map_err(io::Error::other)?;
    }
    Ok(())
}

async fn requests(
    tx: mpsc::Sender<u64>,
    mut rx: mpsc::Receiver<u64>,
    iters: usize,
) -> io::Result<u64> {
    let mut sum = 0u64;
    for i in 0..iters {
        let seq = (i as u64).wrapping_add(1);
        tx.send(seq).await.map_err(io::Error::other)?;
        let reply = rx
            .recv()
            .await
            .ok_or_else(|| io::Error::other("Reply channel closed"))?;
        if reply != seq {
            return Err(io::Error::other("Out-of-order reply"));
        }
        sum = sum.wrapping_add(reply);
    }
    Ok(sum)
}

async fn pingpong(iters: usize) -> io::Result<u64> {
    let (outbound, requests_rx) = mpsc::channel(1);
    let (inbound, replies_rx) = mpsc::channel(1);
    let server = tokio::spawn(reply(requests_rx, inbound));
    let sum = tokio::spawn(requests(outbound, replies_rx, iters)).await??;
    server.await??;
    Ok(sum)
}

async fn sleeping(iters: usize) -> Vec<u64> {
    let mut times = Vec::with_capacity(iters);
    for _ in 0..iters {
        let start = Instant::now();
        tokio::time::sleep(Duration::from_millis(1)).await;
        times.push(start.elapsed().as_nanos() as u64);
    }
    times
}

async fn timers(size: Size) -> io::Result<Vec<u64>> {
    let mut jobs = Vec::with_capacity(size.lanes);
    for _ in 0..size.lanes {
        jobs.push(tokio::spawn(sleeping(size.iters)));
    }
    let mut times = Vec::with_capacity(size.iters * size.lanes);
    for job in jobs {
        times.extend_from_slice(&job.await?);
    }
    Ok(times)
}

async fn read_blocks(size: Size) -> io::Result<u64> {
    let mut file = File::open("input.bin").await?;
    let mut buf = vec![0u8; size.bytes];
    let mut sum = 0u64;
    for _ in 0..size.iters {
        file.read_exact(&mut buf).await?;
        sum = sum.wrapping_add(buf[0] as u64);
        sum = sum.wrapping_add(buf[size.bytes - 1] as u64);
    }
    Ok(sum)
}

async fn read_files(size: Size) -> io::Result<u64> {
    let mut jobs = Vec::with_capacity(size.lanes);
    for _ in 0..size.lanes {
        jobs.push(tokio::spawn(read_blocks(size)));
    }
    let mut sum = 0u64;
    for job in jobs {
        sum = sum.wrapping_add(job.await??);
    }
    Ok(sum)
}

async fn write_blocks(size: Size, block: Arc<Vec<u8>>) -> io::Result<u64> {
    let mut file = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(true)
        .open("output.bin")
        .await?;
    for _ in 0..size.iters {
        file.write_all(&block).await?;
    }
    file.flush().await?;
    file.sync_data().await?;
    Ok((size.iters * size.bytes) as u64)
}

async fn echo(mut stream: TcpStream, size: Size) -> io::Result<()> {
    stream.set_nodelay(true)?;
    let mut data = vec![0u8; size.bytes];
    for _ in 0..size.iters {
        stream.read_exact(&mut data).await?;
        stream.write_all(&data).await?;
    }
    stream.shutdown().await
}

async fn serve(size: Size) -> io::Result<()> {
    let listener = TcpListener::bind("127.0.0.1:0").await?;
    println!("{}", listener.local_addr()?.port());
    io::stdout().flush()?;
    let mut jobs = Vec::with_capacity(size.lanes);
    for _ in 0..size.lanes {
        let (peer, _) = listener.accept().await?;
        jobs.push(tokio::spawn(echo(peer, size)));
    }
    for job in jobs {
        job.await??;
    }
    Ok(())
}

fn checkpoint(name: &str) -> io::Result<()> {
    println!("{name}");
    io::stdout().flush()?;
    if io::stdin().read_line(&mut String::new())? == 0 {
        return Err(io::Error::other("Control pipe closed"));
    }
    Ok(())
}

async fn memory<const N: usize>(tasks: usize) -> io::Result<()> {
    let gate = Arc::new(Semaphore::new(0));
    let count = Arc::new(AtomicUsize::new(0));
    checkpoint("idle")?;
    let mut jobs = Vec::with_capacity(tasks);
    for _ in 0..tasks {
        let gate = gate.clone();
        let count = count.clone();
        jobs.push(tokio::spawn(async move {
            count.fetch_add(1, Ordering::Release);
            if gate.acquire().await.is_ok() {
                return Err(io::Error::other("Unexpectedly acquired a permit"));
            }
            Ok::<_, io::Error>([7u8; N])
        }));
    }
    while count.load(Ordering::Acquire) < tasks {
        std::thread::yield_now();
    }
    checkpoint("parked")?;
    gate.close();
    for job in jobs {
        if job.await?? != [7u8; N] {
            return Err(io::Error::other("Incorrect parked task output"));
        }
    }
    Ok(())
}

fn measure(
    rt: &Runtime,
    case: &str,
    size: Size,
    block: &Arc<Vec<u8>>,
) -> io::Result<(u128, u64, Vec<u64>)> {
    let start = Instant::now();
    let mut times = Vec::new();
    let check = match case {
        "spawn" => rt.block_on(spawning(size))?,
        "chain" => rt.block_on(rt.spawn(chain(size.iters)))??,
        "pingpong" => rt.block_on(pingpong(size.iters))?,
        "yield" => rt.block_on(yields(size))?,
        "mutex" => rt.block_on(mutex(size))?,
        "mpsc" => rt.block_on(channel(size, false))?,
        "reserve" => rt.block_on(channel(size, true))?,
        "notify" => rt.block_on(mixed::notify(size.iters))?,
        "mpsc_work" => rt.block_on(mixed::channel(size, 256))?,
        "mpsc_heavy" => rt.block_on(mixed::channel(size, 4096))?,
        "rwlock" => rt.block_on(mixed::rwlock(size))?,
        "semaphore" => rt.block_on(mixed::semaphore(size))?,
        "oneshot" => rt.block_on(mixed::combinations("oneshot", size))?,
        "select" => rt.block_on(mixed::combinations("select", size))?,
        "join" => rt.block_on(mixed::combinations("join", size))?,
        "timeout" => rt.block_on(mixed::combinations("timeout", size))?,
        "read" => rt.block_on(read_files(size))?,
        "write" => rt.block_on(async { tokio::spawn(write_blocks(size, block.clone())).await? })?,
        "timer" => {
            times = rt.block_on(timers(size))?;
            times.len() as u64
        }
        _ => return Err(io::Error::other("Unknown workload")),
    };
    Ok((start.elapsed().as_nanos(), check, times))
}

fn main() -> io::Result<()> {
    let case = env::var("CASE").map_err(io::Error::other)?;
    let mut size = Size {
        lanes: number("LANES")?,
        iters: number("ITERS")?,
        bytes: number("BYTES")?,
    };
    let warm = number("WARMUP")?;
    let rt = Builder::new_multi_thread()
        .worker_threads(number("WORKERS")?)
        .enable_all()
        .build()?;
    match case.as_str() {
        "parked" => {
            return match size.bytes {
                1 => rt.block_on(memory::<0>(size.lanes)),
                4096 => rt.block_on(memory::<4096>(size.lanes)),
                _ => Err(io::Error::other("Unsupported parked task output size")),
            };
        }
        "tcp" => {
            size.iters += warm;
            return rt.block_on(serve(size));
        }
        _ => {}
    }
    let block = if case == "write" {
        let buf = rt.block_on(tokio::fs::read("seed.bin"))?;
        if buf.len() != size.bytes {
            return Err(io::Error::other("Block length mismatch"));
        }
        Arc::new(buf)
    } else {
        Arc::new(Vec::new())
    };
    let (_, warm_check, _) = measure(
        &rt,
        &case,
        Size {
            iters: warm,
            ..size
        },
        &block,
    )?;
    let (elapsed, check, times) = measure(&rt, &case, size, &block)?;
    println!("{elapsed} {check} {warm_check}");
    for time in times {
        println!("{time}");
    }
    Ok(())
}

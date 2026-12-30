use std::env;
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::sync::{Arc, Barrier};
use std::thread;
use std::time::{Duration, Instant};

fn number(key: &str) -> io::Result<usize> {
    env::var(key)
        .ok()
        .and_then(|s| s.parse().ok())
        .filter(|&n| n > 0)
        .ok_or_else(|| io::Error::other(format!("Invalid client parameter {key}")))
}

fn cpu_ns() -> io::Result<u64> {
    std::fs::read_to_string("/proc/thread-self/schedstat")?
        .split_whitespace()
        .next()
        .and_then(|n| n.parse().ok())
        .ok_or_else(|| io::Error::other("Failed to read client CPU time"))
}

fn main() -> io::Result<()> {
    let port = u16::try_from(number("PORT")?).map_err(io::Error::other)?;
    let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let (lanes, bytes, warm, iters) = (
        number("LANES")?,
        number("BYTES")?,
        number("WARMUP")?,
        number("ITERS")?,
    );
    if bytes < 8 {
        return Err(io::Error::other("Payload too small for sequence number"));
    }
    let gate = Arc::new(Barrier::new(lanes));
    let mut workers = Vec::with_capacity(lanes);
    for id in 0..lanes {
        let gate = gate.clone();
        let timeout = Duration::from_secs(10);
        let mut socket = TcpStream::connect_timeout(&addr, timeout)?;
        socket.set_nodelay(true)?;
        socket.set_read_timeout(Some(timeout))?;
        socket.set_write_timeout(Some(timeout))?;
        workers.push(thread::spawn(move || -> io::Result<_> {
            let mut msg = vec![id as u8; bytes];
            let mut reply = vec![0; bytes];
            let mut samples = Vec::with_capacity(iters);
            let mut round_trip = |seq: usize| -> io::Result<u64> {
                msg[..8].copy_from_slice(&(seq as u64).to_le_bytes());
                let start = Instant::now();
                socket.write_all(&msg)?;
                socket.read_exact(&mut reply)?;
                let elapsed = start.elapsed().as_nanos() as u64;
                if msg != reply {
                    return Err(io::Error::other("Echo payload mismatch"));
                }
                Ok(elapsed)
            };
            let warmup = (0..warm).try_for_each(|i| round_trip(i).map(|_| ()));
            let cpu_start = cpu_ns();
            gate.wait();
            let cpu_start = cpu_start?;
            warmup?;
            let start = Instant::now();
            for i in 0..iters {
                samples.push(round_trip(warm + i)?);
            }
            let end = Instant::now();
            Ok((start, end, samples, cpu_ns()?.saturating_sub(cpu_start)))
        }));
    }
    let mut first: Option<Instant> = None;
    let mut last: Option<Instant> = None;
    let mut times = Vec::with_capacity(iters * lanes);
    let mut cpu = 0u64;
    for worker in workers {
        let (start, end, samples, ns) = worker
            .join()
            .map_err(|_| io::Error::other("Client thread panicked"))??;
        cpu += ns;
        first = Some(first.map_or(start, |t| t.min(start)));
        last = Some(last.map_or(end, |t| t.max(end)));
        times.extend(samples);
    }
    let wall = last
        .zip(first)
        .ok_or_else(|| io::Error::other("No client samples"))?;
    println!(
        "{} {} {} {cpu}",
        wall.0.duration_since(wall.1).as_nanos(),
        times.len(),
        warm * lanes
    );
    let mut out = io::BufWriter::new(io::stdout().lock());
    for time in times {
        writeln!(out, "{time}")?;
    }
    out.flush()
}

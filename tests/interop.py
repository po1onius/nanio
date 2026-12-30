import concurrent.futures
import os
import pathlib
import random
import selectors
import socket
import subprocess
import sys
import time

clients = 32


def roundtrip(endpoint, i):
    data = bytes(range(256)) * (i * 127) + bytes(range(i))
    received = bytearray()
    with socket.create_connection(endpoint, timeout=10) as conn:
        conn.settimeout(10)
        conn.sendall(data)
        conn.shutdown(socket.SHUT_WR)
        while True:
            block = conn.recv(8191)
            if not block:
                break
            received.extend(block)
    if received != data:
        raise RuntimeError(f"Echo mismatch for client {i}")
    return len(received)


def backpressure(endpoint):
    size = 16 * 1024 * 1024
    data = random.Random(501).randbytes(size)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conn:
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16384)
        conn.settimeout(10)
        conn.connect(endpoint)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            def send():
                conn.sendall(data)
                conn.shutdown(socket.SHUT_WR)

            writer = pool.submit(send)
            time.sleep(0.08)
            offset = 0
            while chunk := conn.recv(65536):
                if data[offset:offset + len(chunk)] != chunk:
                    raise RuntimeError(f"Slow reader received incorrect data at offset {offset}")
                offset += len(chunk)
            writer.result()
            if offset != size:
                raise RuntimeError(f"Slow reader received {offset} bytes, expected {size}")
    print(f"TCP send backpressure check passed for {size} bytes")


def verify(executable):
    env = dict(os.environ, NANIO_CLIENTS=str(clients + 1))
    server = subprocess.Popen([executable], stdout=subprocess.PIPE, env=env)
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(server.stdout, selectors.EVENT_READ)
            if not sel.select(10):
                raise TimeoutError("Timed out waiting for echo server port")
            line = server.stdout.readline().decode().strip()
        host, port = line.rsplit(":", 1)
        if host != "127.0.0.1":
            raise RuntimeError(f"Expected a loopback address, got {host}")
        with concurrent.futures.ThreadPoolExecutor(max_workers=clients) as pool:
            tasks = [pool.submit(roundtrip, (host, int(port)), i) for i in range(clients)]
            size = sum(task.result() for task in tasks)
        backpressure((host, int(port)))
        status = server.wait(timeout=10)
        if status != 0:
            raise RuntimeError(f"Echo server exited with status {status}")
        print(f"Independent TCP client check passed with {clients} connections and {size} total echoed bytes")
    finally:
        if server.poll() is None:
            server.kill()
        server.wait()
        server.stdout.close()


if __name__ == "__main__":
    verify(pathlib.Path(sys.argv[1]).resolve())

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
        raise RuntimeError(f"客户端 {i} 的回显内容不一致")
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
                    raise RuntimeError(f"慢速接收时回显内容错误，位置 {offset}")
                offset += len(chunk)
            writer.result()
            if offset != size:
                raise RuntimeError(f"慢速接收时回显长度错误，实际 {offset}，期望 {size}")
    print(f"TCP 发送背压检查通过，往返 {size} 字节")


def verify(executable):
    env = dict(os.environ, NANIO_CLIENTS=str(clients + 1))
    server = subprocess.Popen([executable], stdout=subprocess.PIPE, env=env)
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(server.stdout, selectors.EVENT_READ)
            if not sel.select(10):
                raise TimeoutError("等待回显端口超时")
            line = server.stdout.readline().decode().strip()
        host, port = line.rsplit(":", 1)
        if host != "127.0.0.1":
            raise RuntimeError(f"预期回环地址，得到 {host}")
        with concurrent.futures.ThreadPoolExecutor(max_workers=clients) as pool:
            tasks = [pool.submit(roundtrip, (host, int(port)), i) for i in range(clients)]
            size = sum(task.result() for task in tasks)
        backpressure((host, int(port)))
        status = server.wait(timeout=10)
        if status != 0:
            raise RuntimeError(f"回显服务异常退出，状态码 {status}")
        print(f"独立 TCP 客户端验证通过，共 {clients} 个连接，往返 {size} 字节")
    finally:
        if server.poll() is None:
            server.kill()
        server.wait()
        server.stdout.close()


if __name__ == "__main__":
    verify(pathlib.Path(sys.argv[1]).resolve())

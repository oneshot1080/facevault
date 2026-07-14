import os
import socket
import threading
import time

import pytest

from facevault.service.named_pipe_proxy import PIPE_NAME, NamedPipeProxy


def test_production_named_pipe_contract():
    assert PIPE_NAME == "FaceVault"
    assert NamedPipeProxy is not None


@pytest.mark.skipif(os.name != "nt", reason="Named Pipe transport is Windows-only")
def test_named_pipe_proxy_forwards_bytes_to_loopback_server():
    import pywintypes
    import win32con
    import win32file

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    received = []

    def echo_server():
        connection, _ = listener.accept()
        with connection:
            received.append(connection.recv(4))
            connection.sendall(b"pong")

    server_thread = threading.Thread(target=echo_server, daemon=True)
    server_thread.start()
    proxy = NamedPipeProxy(target_port=port).start()
    handle = None
    try:
        deadline = time.time() + 5
        while handle is None and time.time() < deadline:
            try:
                handle = win32file.CreateFile(
                    r"\\.\pipe\FaceVault",
                    win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                    0,
                    None,
                    win32con.OPEN_EXISTING,
                    0,
                    None,
                )
            except pywintypes.error as exc:
                if exc.winerror not in (2, 231):
                    raise
                time.sleep(0.05)
        assert handle is not None
        win32file.WriteFile(handle, b"ping")
        _, response = win32file.ReadFile(handle, 4)
        assert response == b"pong"
        assert received == [b"ping"]
    finally:
        if handle is not None:
            win32file.CloseHandle(handle)
        proxy.stop()
        listener.close()
        server_thread.join(timeout=2)


@pytest.mark.skipif(os.name != "nt", reason="Named Pipe transport is Windows-only")
def test_named_pipe_proxy_accepts_two_concurrent_clients():
    import pywintypes
    import win32con
    import win32file

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(2)

    def echo_server():
        workers = []
        for _ in range(2):
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            worker = threading.Thread(
                target=lambda conn: (conn.sendall(conn.recv(4)), conn.close()),
                args=(connection,),
                daemon=True,
            )
            workers.append(worker)
            worker.start()
        for worker in workers:
            worker.join(timeout=2)

    server_thread = threading.Thread(target=echo_server, daemon=True)
    server_thread.start()
    proxy = NamedPipeProxy(target_port=listener.getsockname()[1]).start()
    handles = []
    try:
        deadline = time.time() + 5
        while len(handles) < 2 and time.time() < deadline:
            try:
                handles.append(win32file.CreateFile(
                    r"\\.\pipe\FaceVault",
                    win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                    0, None, win32con.OPEN_EXISTING, 0, None,
                ))
            except pywintypes.error as exc:
                if exc.winerror not in (2, 231):
                    raise
                time.sleep(0.05)

        assert len(handles) == 2
        for handle in handles:
            win32file.WriteFile(handle, b"ping")
        responses = []
        readers = [
            threading.Thread(
                target=lambda handle: responses.append(win32file.ReadFile(handle, 4)[1]),
                args=(handle,),
            )
            for handle in handles
        ]
        for reader in readers:
            reader.start()
        for reader in readers:
            reader.join(timeout=3)
        assert not any(reader.is_alive() for reader in readers)
        assert responses == [b"ping", b"ping"]
    finally:
        for handle in handles:
            win32file.CloseHandle(handle)
        proxy.stop()
        listener.close()
        server_thread.join(timeout=2)

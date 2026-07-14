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

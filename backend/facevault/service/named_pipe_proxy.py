"""Windows Named Pipe byte-stream adapter for the loopback gRPC server."""

from __future__ import annotations

import socket
import threading
import time

PIPE_NAME = "FaceVault"
PIPE_PATH = rf"\\.\pipe\{PIPE_NAME}"


class NamedPipeProxy:
    def __init__(self, target_host: str = "127.0.0.1", target_port: int = 50051):
        self.target_host = target_host
        self.target_port = target_port
        self._stop = threading.Event()
        self._thread = None
        self._handles = set()
        self._workers = set()

    def start(self):
        if self._thread and self._thread.is_alive():
            return self
        self._thread = threading.Thread(target=self._run, name="facevault-named-pipe", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        try:
            import win32con
            import win32file

            wake_handle = win32file.CreateFile(
                PIPE_PATH,
                win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                0,
                None,
                win32con.OPEN_EXISTING,
                0,
                None,
            )
            win32file.CloseHandle(wake_handle)
        except Exception:
            pass
        if self._thread:
            self._thread.join(timeout=2)
        for worker in list(self._workers):
            worker.join(timeout=2)

    def _run(self):
        try:
            import win32file
            import win32pipe
            import pywintypes
        except ImportError:
            return

        while not self._stop.is_set():
            handle = win32pipe.CreateNamedPipe(
                PIPE_PATH,
                win32pipe.PIPE_ACCESS_DUPLEX,
                win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE | win32pipe.PIPE_WAIT,
                win32pipe.PIPE_UNLIMITED_INSTANCES,
                65536,
                65536,
                0,
                None,
            )
            self._handles.add(handle)
            try:
                try:
                    win32pipe.ConnectNamedPipe(handle, None)
                except pywintypes.error as exc:
                    if exc.winerror != 535:  # ERROR_PIPE_CONNECTED
                        raise
                if self._stop.is_set():
                    break
                worker = threading.Thread(
                    target=self._serve_connection,
                    args=(handle, win32file, win32pipe),
                    daemon=True,
                )
                self._workers.add(worker)
                worker.start()
                handle = None
            except Exception:
                pass
            finally:
                if handle is not None:
                    self._close_handle(handle, win32file, win32pipe)

    def _serve_connection(self, handle, win32file, win32pipe):
        try:
            # Synchronous reads on a duplex handle can block a concurrent
            # WriteFile. Non-blocking polling keeps both stream directions
            # live for gRPC's bidirectional byte stream.
            win32pipe.SetNamedPipeHandleState(
                handle,
                win32pipe.PIPE_READMODE_BYTE | win32pipe.PIPE_NOWAIT,
                None,
                None,
            )
            self._forward(handle, win32file)
        finally:
            self._close_handle(handle, win32file, win32pipe)
            self._workers.discard(threading.current_thread())

    def _close_handle(self, handle, win32file, win32pipe):
        self._handles.discard(handle)
        try:
            win32pipe.DisconnectNamedPipe(handle)
            win32file.CloseHandle(handle)
        except Exception:
            pass

    def _forward(self, handle, win32file):
        sock = socket.create_connection((self.target_host, self.target_port), timeout=5)
        sock.settimeout(None)

        def pipe_to_socket():
            try:
                while not self._stop.is_set():
                    try:
                        _, data = win32file.ReadFile(handle, 65536)
                    except Exception as exc:
                        if getattr(exc, "winerror", None) == 232:  # ERROR_NO_DATA
                            time.sleep(0.01)
                            continue
                        raise
                    if not data:
                        break
                    sock.sendall(data)
            except Exception:
                pass
            finally:
                try:
                    sock.shutdown(socket.SHUT_WR)
                except Exception:
                    pass

        def socket_to_pipe():
            try:
                while not self._stop.is_set():
                    data = sock.recv(65536)
                    if not data:
                        break
                    win32file.WriteFile(handle, data)
            except Exception:
                pass

        left = threading.Thread(target=pipe_to_socket, daemon=True)
        right = threading.Thread(target=socket_to_pipe, daemon=True)
        left.start()
        right.start()
        left.join()
        right.join(timeout=2)
        sock.close()

"""Authenticated loopback HTTP server for the desktop backend."""

from __future__ import annotations

from datetime import datetime, timezone
import ctypes
import hmac
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


logger = logging.getLogger(__name__)
_MAX_BODY_BYTES = 1_048_576


def _pid_exists(pid: int) -> bool:
    """Return whether a process exists without raising for expected races."""
    if pid <= 0:
        return False
    if os.name == "nt":
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class _HttpHandler(BaseHTTPRequestHandler):
    server: ThreadingHTTPServer

    def log_message(self, _format: str, *_args: object) -> None:
        """Keep request paths and headers out of logs."""

    def handle_one_request(self) -> None:
        self.raw_requestline = self.rfile.readline(65537)
        if len(self.raw_requestline) > 65536:
            self._error(414, "validation_error", "Request line is too long")
            return
        if not self.raw_requestline:
            self.close_connection = True
            return
        if not self.parse_request() or not self._authenticated():
            return
        handler = getattr(self, f"do_{self.command}", None)
        if handler is None:
            self._error(404, "not_found", "Not found")
            return
        handler()
        self.wfile.flush()

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "timestamp": datetime.now(timezone.utc).isoformat()})
            return
        self._error(404, "not_found", "Not found")

    def do_POST(self) -> None:
        if self._read_json() is None:
            return
        self._error(404, "not_found", "Not found")

    def _authenticated(self) -> bool:
        controller = self.server.controller
        supplied = self.headers.get("X-FaceVault-Token", "")
        if not hmac.compare_digest(
            supplied.encode("utf-8", "surrogatepass"),
            controller.launch_token.encode("utf-8", "surrogatepass"),
        ):
            self._error(401, "unauthorized", "Unauthorized")
            return False
        return True

    def _read_json(self) -> object | None:
        content_type = self.headers.get("Content-Type", "")
        if content_type.split(";", 1)[0].strip().lower() != "application/json":
            self._error(400, "validation_error", "Content-Type must be application/json")
            return None
        try:
            content_length = int(self.headers["Content-Length"])
        except (KeyError, ValueError):
            self._error(400, "validation_error", "Content-Length is required")
            return None
        if not 0 <= content_length <= _MAX_BODY_BYTES:
            self._error(400, "validation_error", "Request body is too large")
            return None
        try:
            payload = json.loads(self.rfile.read(content_length))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._error(400, "validation_error", "Invalid JSON body")
            return None
        if not isinstance(payload, dict):
            self._error(400, "validation_error", "JSON body must be an object")
            return None
        return payload

    def _error(self, status: int, code: str, message: str) -> None:
        self._send_json(status, {"code": code, "message": message})

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class HttpServerController:
    """Own the loopback server and stop it when its desktop parent exits."""

    def __init__(self, backend_api: object, launch_token: str, parent_pid: int, host: str, port: int):
        if host != "127.0.0.1" or port != 0:
            raise ValueError("HTTP transport must bind to 127.0.0.1:0")
        self.backend_api = backend_api
        self.launch_token = launch_token
        self._server = ThreadingHTTPServer((host, port), _HttpHandler)
        self._server.daemon_threads = True
        self._server.controller = self
        self.host, self.port = self._server.server_address[:2]
        self._stopping = threading.Event()
        self._closed = threading.Event()
        self._server_thread = threading.Thread(target=self._serve, name="facevault-http", daemon=True)
        self._parent_thread = threading.Thread(
            target=self._watch_parent,
            args=(parent_pid,),
            name="facevault-parent-watch",
            daemon=True,
        )

    def start(self) -> "HttpServerController":
        self._server.timeout = 0.1
        self._server_thread.start()
        self._parent_thread.start()
        return self

    def shutdown(self) -> None:
        self._stopping.set()

    def wait_closed(self, timeout: float | None = None) -> bool:
        return self._closed.wait(timeout)

    def _serve(self) -> None:
        try:
            while not self._stopping.is_set():
                self._server.handle_request()
        finally:
            self._server.server_close()
            self._closed.set()

    def _watch_parent(self, parent_pid: int) -> None:
        while not self._stopping.wait(0.1):
            if not _pid_exists(parent_pid):
                logger.info("Desktop parent process exited; stopping HTTP server")
                self.shutdown()
                return


def serve_http(
    backend_api: object,
    launch_token: str,
    parent_pid: int,
    host: str = "127.0.0.1",
    port: int = 0,
) -> HttpServerController:
    """Start the authenticated HTTP server on an OS-selected loopback port."""
    if not launch_token:
        raise ValueError("launch_token must be nonempty")
    return HttpServerController(backend_api, launch_token, parent_pid, host, port).start()

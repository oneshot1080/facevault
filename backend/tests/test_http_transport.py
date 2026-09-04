import json
import os
import queue
import subprocess
import sys
import threading
from http.client import HTTPConnection
from pathlib import Path

TOKEN = "test-launch-token"


def request(server, method, path, *, token=None, body=None, content_type=None):
    headers = {}
    if token is not None:
        headers["X-FaceVault-Token"] = token
    if content_type is not None:
        headers["Content-Type"] = content_type
    connection = HTTPConnection(server.host, server.port, timeout=2)
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        raw = response.read().decode("utf-8")
        return response.status, raw, json.loads(raw)
    finally:
        connection.close()


def test_health_requires_the_launch_token_on_loopback(http_server):
    assert http_server.host == "127.0.0.1"

    for token in (None, "wrong-token"):
        status, raw, payload = request(http_server, "GET", "/health", token=token)
        assert status == 401
        assert payload == {"code": "unauthorized", "message": "Unauthorized"}
        assert TOKEN not in raw

    status, raw, payload = request(http_server, "GET", "/health", token=TOKEN)
    assert status == 200
    assert payload["status"] == "ok"
    assert isinstance(payload["timestamp"], str)
    assert TOKEN not in raw


def test_unsupported_method_and_non_ascii_token_return_standard_unauthorized(http_server):
    for method, token in (("PUT", None), ("GET", "é")):
        status, raw, payload = request(http_server, method, "/health", token=token)
        assert status == 401
        assert payload == {"code": "unauthorized", "message": "Unauthorized"}
        assert TOKEN not in raw


def test_malformed_json_returns_a_standard_error_without_the_token(http_server):
    status, raw, payload = request(
        http_server,
        "POST",
        "/health",
        token=TOKEN,
        body=b"{broken",
        content_type="application/json",
    )

    assert status == 400
    assert payload == {"code": "validation_error", "message": "Invalid JSON body"}
    assert TOKEN not in raw


def test_json_null_is_rejected_with_a_standard_error(http_server):
    status, _raw, payload = request(
        http_server,
        "POST",
        "/health",
        token=TOKEN,
        body=b"null",
        content_type="application/json",
    )

    assert status == 400
    assert payload == {"code": "validation_error", "message": "JSON body must be an object"}


def test_cli_readiness_port_serves_authenticated_health(tmp_path):
    token = "cli-test-launch-token"
    backend_dir = Path(__file__).resolve().parents[1]
    environment = os.environ | {"USERPROFILE": str(tmp_path / "home")}
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "facevault.main",
            "run-http",
            "--launch-token",
            token,
            "--parent-pid",
            str(os.getpid()),
        ],
        cwd=backend_dir,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    lines = queue.Queue()
    reader = threading.Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True)
    reader.start()
    try:
        line = lines.get(timeout=20)
        readiness = json.loads(line)
        assert readiness["status"] == "ready"
        assert isinstance(readiness["port"], int)
        connection = HTTPConnection("127.0.0.1", readiness["port"], timeout=2)
        try:
            connection.request("GET", "/health", headers={"X-FaceVault-Token": token})
            response = connection.getresponse()
            assert response.status == 200
            assert json.loads(response.read())["status"] == "ok"
        finally:
            connection.close()
    finally:
        process.terminate()
        process.wait(timeout=10)
        assert process.stdout.read() == ""


def test_already_dead_parent_shuts_the_server_down():
    from facevault.service.http_server import serve_http

    server = serve_http(object(), TOKEN, 999_999_999)

    assert server.wait_closed(timeout=2)

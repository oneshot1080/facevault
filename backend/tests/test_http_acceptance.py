import json
import os
import queue
import subprocess
import sys
import threading
import time
from http.client import HTTPConnection
from pathlib import Path

import cv2
import numpy as np
import pytest

TOKEN = "acceptance-launch-token"


def _create_sample_image(path: Path):
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    cv2.putText(img, "test", (10, 50), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
    cv2.imwrite(str(path), img)


def test_end_to_end_http_acceptance(tmp_path):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    watched_dir = tmp_path / "watched"
    watched_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    _create_sample_image(watched_dir / "sample1.jpg")

    real_profile = Path(os.environ.get("USERPROFILE", str(Path.home())))
    if (real_profile / ".insightface").exists():
        try:
            import _winapi
            _winapi.CreateJunction(str(real_profile / ".insightface"), str(home_dir / ".insightface"))
        except Exception:
            pass
    if (real_profile / ".cache").exists():
        try:
            import _winapi
            _winapi.CreateJunction(str(real_profile / ".cache"), str(home_dir / ".cache"))
        except Exception:
            pass

    backend_dir = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment["USERPROFILE"] = str(home_dir)
    environment["LOCALAPPDATA"] = str(home_dir / "AppData" / "Local")
    environment["PYTHONUNBUFFERED"] = "1"

    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "facevault.main",
            "run-http",
            "--launch-token",
            TOKEN,
            "--parent-pid",
            str(os.getpid()),
        ],
        cwd=backend_dir,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    stdout_lines = queue.Queue()
    all_stderr = []
    all_stdout = []

    def _drain_stream(stream, q=None, acc=None):
        for line in iter(stream.readline, ""):
            if acc is not None:
                acc.append(line)
            if q is not None:
                q.put(line)

    threading.Thread(target=_drain_stream, args=(process.stdout, stdout_lines, all_stdout), daemon=True).start()
    threading.Thread(target=_drain_stream, args=(process.stderr, None, all_stderr), daemon=True).start()

    try:
        readiness_line = stdout_lines.get(timeout=25)
        readiness = json.loads(readiness_line)
        assert readiness["status"] == "ready"
        port = readiness["port"]
        assert isinstance(port, int) and port > 0

        def request(method, path, body=None, token=TOKEN):
            headers = {}
            if token:
                headers["X-FaceVault-Token"] = token
            payload = None
            if body is not None:
                payload = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn = HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                conn.request(method, path, body=payload, headers=headers)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8")
                data = json.loads(raw) if raw else {}
                return resp.status, data
            finally:
                conn.close()

        # 1. Verify health
        status, data = request("GET", "/health")
        assert status == 200
        assert data["status"] == "ok"

        # 2. Configure folders and settings
        status, data = request("PATCH", "/folders", {"watchedFolders": [str(watched_dir)], "excludeFolders": []})
        assert status == 200
        assert data["success"] is True

        status, data = request("GET", "/folders")
        assert status == 200
        assert str(watched_dir) in data["watchedFolders"]

        status, data = request("PATCH", "/config", {"settings": {"output_dir": str(output_dir), "gpu_backend": "cpu"}})
        assert status == 200

        # 3. Start scan and poll to terminal state
        status, data = request("POST", "/operations/scan", {"paths": [str(watched_dir)], "forceReprocess": False})
        assert status == 202
        scan_id = data["id"]
        assert data["kind"] == "scan"

        deadline = time.time() + 90.0
        terminal_op = None
        op = None
        while time.time() < deadline:
            status, op = request("GET", f"/operations/{scan_id}")
            assert status == 200
            if op["finished"]:
                terminal_op = op
                break
            time.sleep(0.5)

        assert terminal_op is not None, f"Scan operation timed out; last op state: {op}"
        assert terminal_op["finished"] is True
        assert terminal_op["cancelled"] is False
        assert terminal_op["total"] >= 1
        assert terminal_op["processed"] >= 1

        # 4. Verify dashboard and event log
        status, dashboard = request("GET", "/dashboard")
        assert status == 200
        assert "totalPhotos" in dashboard
        assert "activePersons" in dashboard
        assert "stagingItemsCount" in dashboard

        status, events = request("GET", "/events?limit=10&offset=0")
        assert status == 200
        assert "items" in events
        assert "total" in events

        # 5. Start a second scan and cancel it
        for i in range(5):
            _create_sample_image(watched_dir / f"bulk_{i}.jpg")

        status, data = request("POST", "/operations/scan", {"paths": [str(watched_dir)], "forceReprocess": True})
        assert status == 202
        scan2_id = data["id"]

        status, cancel_res = request("POST", f"/operations/{scan2_id}/cancel")
        assert status == 200

        deadline = time.time() + 15.0
        cancelled_op = None
        while time.time() < deadline:
            status, op = request("GET", f"/operations/{scan2_id}")
            assert status == 200
            if op["finished"]:
                cancelled_op = op
                break
            time.sleep(0.3)

        assert cancelled_op is not None, "Cancelled scan did not finish"
        assert cancelled_op["cancelled"] is True

        # 6. Shut down backend
        status, shutdown_data = request("POST", "/backend/shutdown")
        assert status == 200
        assert shutdown_data["success"] is True

        process.wait(timeout=10)
        assert process.returncode == 0
    finally:
        if process.poll() is None or process.poll() != 0:
            log_file = home_dir / ".facevault" / "facevault.log"
            if log_file.exists():
                print("\n--- FACEVAULT LOG ---\n", log_file.read_text(encoding="utf-8", errors="replace"))
            print("\n--- PROCESS STDOUT ---\n", "".join(all_stdout))
            print("\n--- PROCESS STDERR ---\n", "".join(all_stderr))
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)

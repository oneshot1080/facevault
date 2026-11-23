"""Comprehensive live E2E + AI accuracy verification suite for the Rust facevault-backend."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np
from PIL import Image


REPO_ROOT = Path(__file__).resolve().parents[2]
RUST_BIN = REPO_ROOT / "backend-rs" / "target" / "release" / "facevault-backend"
VENV_SITE = REPO_ROOT / ".venv" / "lib" / "python3.11" / "site-packages"
ORT_CAPI = VENV_SITE / "onnxruntime" / "capi"
OV_LIBS = VENV_SITE / "openvino" / "libs"


def _backend_env(
    token: str,
    parent_pid: int,
    db_path: Path,
    *,
    standalone_env: bool = False,
) -> dict[str, str]:
    env = os.environ.copy()
    env["FACEVAULT_LAUNCH_TOKEN"] = token
    env["FACEVAULT_PARENT_PID"] = str(parent_pid)
    env["FACEVAULT_DB_PATH"] = str(db_path)
    if standalone_env:
        env.pop("LD_LIBRARY_PATH", None)
        env.pop("ORT_DYLIB_PATH", None)
    else:
        ld_parts = [str(ORT_CAPI), str(OV_LIBS)]
        if env.get("LD_LIBRARY_PATH"):
            ld_parts.append(env["LD_LIBRARY_PATH"])
        env["LD_LIBRARY_PATH"] = ":".join(ld_parts)
        ort_so = ORT_CAPI / "libonnxruntime.so.1.24.1"
        if ort_so.is_file():
            env["ORT_DYLIB_PATH"] = str(ort_so)
    return env


def _spawn_rust_backend(
    db_path: Path,
    token: str = "test-launch-token-1234",
    parent_pid: int | None = None,
    *,
    standalone_env: bool = False,
) -> tuple[subprocess.Popen[str], int, float]:
    pid = parent_pid if parent_pid is not None else os.getpid()
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        [str(RUST_BIN), "run-http"],
        cwd=str(REPO_ROOT),
        env=_backend_env(token, pid, db_path, standalone_env=standalone_env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    line = proc.stdout.readline()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if not line:
        stderr = proc.stderr.read() if proc.stderr else ""
        raise RuntimeError(f"Rust backend exited before ready (rc={proc.poll()}): {stderr}")
    payload = json.loads(line.strip())
    assert payload.get("status") == "ready", f"Unexpected ready payload: {payload}"
    port = int(payload["port"])
    assert 1 <= port <= 65535
    return proc, port, elapsed_ms


def _req(
    port: int,
    method: str,
    path: str,
    token: str | None = "test-launch-token-1234",
    body: object | None = None,
    raw_body: bytes | None = None,
    content_type: str | None = "application/json",
) -> tuple[int, dict]:
    headers: dict[str, str] = {}
    if token is not None:
        headers["X-FaceVault-Token"] = token
    data: bytes | None = None
    if raw_body is not None:
        data = raw_body
        if content_type is not None:
            headers["Content-Type"] = content_type
    elif body is not None:
        data = json.dumps(body).encode("utf-8")
        if content_type is not None:
            headers["Content-Type"] = content_type
    request = Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urlopen(request, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as err:
        raw = err.read().decode("utf-8")
        return err.code, json.loads(raw)


def _poll_op(port: int, op_id: str, timeout: float = 60.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, op = _req(port, "GET", f"/operations/{op_id}")
        assert code == 200, op
        if op.get("finished"):
            return op
        time.sleep(0.1)
    raise TimeoutError(f"Operation {op_id} did not finish in {timeout}s")


def _save_astronaut_face(path: Path) -> Path:
    from skimage.data import astronaut

    img = Image.fromarray(astronaut())
    img.save(path, format="JPEG", quality=95)
    return path


def _save_blank_image(path: Path, color: tuple[int, int, int] = (40, 80, 120)) -> Path:
    img = Image.new("RGB", (320, 320), color=color)
    img.save(path, format="JPEG", quality=90)
    return path


def _save_test_video(face_img_path: Path, video_path: Path) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-loop",
            "1",
            "-i",
            str(face_img_path),
            "-t",
            "1.5",
            "-vf",
            "scale=512:512",
            "-c:v",
            "mpeg4",
            "-pix_fmt",
            "yuv420p",
            str(video_path),
        ],
        check=True,
    )
    return video_path


def test_startup_latency_auth_and_validation() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "fv.db"
        proc, port, startup_ms = _spawn_rust_backend(db_path, standalone_env=True)
        print(f"\n[METRIC] Rust backend cold startup time: {startup_ms:.1f} ms (port={port})")
        assert startup_ms < 1000.0, f"Startup too slow: {startup_ms:.1f} ms"

        try:
            code, data = _req(port, "GET", "/health")
            assert code == 200 and data["status"] == "ok"

            for bad_tok in [None, "", "wrong-token"]:
                c, d = _req(port, "GET", "/health", token=bad_tok)
                assert c == 401 and d["code"] == "unauthorized"
                c2, d2 = _req(port, "GET", "/does-not-exist", token=bad_tok)
                assert c2 == 401 and d2["code"] == "unauthorized"

            c, d = _req(port, "GET", "/nonexistent")
            assert c == 404 and d["code"] == "not_found"
            c, d = _req(port, "PUT", "/health")
            assert c == 404 and d["code"] == "not_found"

            c, d = _req(port, "PATCH", "/config", raw_body=b"{}", content_type="text/plain")
            assert c == 400 and d["code"] == "validation_error"
            c, d = _req(port, "PATCH", "/config", raw_body=b"{bad json")
            assert c == 400 and d["code"] == "validation_error"
            c, d = _req(port, "PATCH", "/config", raw_body=b'{"settings": NaN}')
            assert c == 400 and d["code"] == "validation_error"
            c, d = _req(port, "PATCH", "/config", raw_body=b"[1, 2, 3]")
            assert c == 400 and d["code"] == "validation_error"
            c, d = _req(port, "PATCH", "/config", body={"settings": {}, "extra": 1})
            assert c == 400 and "Unsupported field" in d["message"]
            c, d = _req(port, "PATCH", "/config", body={})
            assert c == 400 and "Missing field" in d["message"]
            c, d = _req(port, "GET", "/events?filterActor=invalid")
            assert c == 400
            c, d = _req(port, "GET", "/staging?tagMode=invalid")
            assert c == 400
            c, d = _req(port, "GET", "/health?foo=bar")
            assert c == 400

            # Duplicate instance lock check: 2nd process on same DB/lock dir exits cleanly with rc=0
            dup = subprocess.run(
                [str(RUST_BIN), "run-http"],
                cwd=str(REPO_ROOT),
                env=_backend_env("tok2", os.getpid(), db_path, standalone_env=True),
                capture_output=True,
                text=True,
                timeout=5,
            )
            assert dup.returncode == 0
            assert dup.stdout.strip() == ""

            c, d = _req(port, "POST", "/backend/shutdown")
            assert c == 200 and d["success"] is True
            assert proc.wait(timeout=5) == 0
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)


def test_parent_pid_auto_exit() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "fv_parent.db"
        dummy_parent = subprocess.Popen(["sleep", "0.4"])
        proc, port, _ = _spawn_rust_backend(
            db_path, parent_pid=dummy_parent.pid, standalone_env=True
        )
        try:
            c, _ = _req(port, "GET", "/health")
            assert c == 200
            dummy_parent.wait(timeout=5)
            rc = proc.wait(timeout=5)
            assert rc == 0, f"Expected clean auto-exit after parent died, got rc={rc}"
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)


def test_ai_embedding_parity_vs_python_insightface_and_standalone_openvino() -> None:
    """Compare Rust SCRFD+ArcFace 512-d embedding against Python InsightFace on real face
    AND verify standalone execution WITHOUT LD_LIBRARY_PATH / ORT_DYLIB_PATH."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        face_jpg = _save_astronaut_face(tmp_dir / "astronaut.jpg")

        import cv2
        import insightface

        app = insightface.app.FaceAnalysis(name="buffalo_l", providers=["CPUExecutionProvider"])
        app.prepare(ctx_id=-1, det_size=(640, 640))
        img_bgr = cv2.imread(str(face_jpg))
        py_faces = app.get(img_bgr)
        assert len(py_faces) >= 1
        py_emb = py_faces[0].normed_embedding.astype(np.float32)

        db_path = tmp_dir / "fv_ai.db"
        out_dir = tmp_dir / "Library"
        # NOTE: standalone_env=True -> NO LD_LIBRARY_PATH, NO ORT_DYLIB_PATH!
        proc, port, _ = _spawn_rust_backend(db_path, standalone_env=True)
        try:
            c, _ = _req(port, "PATCH", "/config", body={"settings": {"output_dir": str(out_dir)}})
            assert c == 200

            c, bench = _req(port, "POST", "/operations/gpu-benchmark")
            assert c == 200, bench
            print(
                f"[METRIC] Standalone Benchmark: {bench['iterationsPerSecond']:.2f} it/s | "
                f"backend={bench['backendUsed']} | device={bench['deviceName']}"
            )
            assert bench["iterationsPerSecond"] > 0
            assert bench["backendUsed"] == "openvino"

            c, enrolled = _req(
                port,
                "POST",
                "/persons/enroll",
                body={"name": "Eileen", "samplePaths": [str(face_jpg)]},
            )
            assert c == 201, enrolled
            assert enrolled["samplesEnrolled"] == 1
            _poll_op(port, enrolled["retroOperationId"])

            # Also test POST /persons/:id/enroll & POST /persons/:id/samples
            c, enrolled2 = _req(
                port,
                "POST",
                f"/persons/{enrolled['personId']}/enroll",
                body={"samplePaths": [str(face_jpg)]},
            )
            assert c == 200 and enrolled2["samplesEnrolled"] == 1
            _poll_op(port, enrolled2["retroOperationId"])

            c, added = _req(
                port,
                "POST",
                f"/persons/{enrolled['personId']}/samples",
                body={"samplePath": str(face_jpg)},
            )
            assert c == 200 and added["success"] is True

            # Blank image sample -> 400 (no face detected)
            blank = _save_blank_image(tmp_dir / "blank.jpg")
            c, no_face_err = _req(
                port,
                "POST",
                f"/persons/{enrolled['personId']}/samples",
                body={"samplePath": str(blank)},
            )
            assert c == 400 and "no face" in no_face_err["message"].lower()

            con = sqlite3.connect(db_path)
            row = con.execute("SELECT vector, dim FROM embeddings LIMIT 1").fetchone()
            con.close()
            assert row is not None and row[1] == 512
            rs_emb = np.frombuffer(row[0], dtype=np.float32)
            assert rs_emb.shape == (512,)

            cos_sim = float(np.dot(py_emb, rs_emb) / (np.linalg.norm(py_emb) * np.linalg.norm(rs_emb)))
            print(f"[METRIC] Rust vs Python InsightFace ArcFace cosine similarity: {cos_sim:.6f}")
            assert cos_sim > 0.98, f"Embedding mismatch vs Python InsightFace! cos_sim={cos_sim}"

            _req(port, "POST", "/backend/shutdown")
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)


def test_full_library_workflow_all_endpoints() -> None:
    """End-to-end test covering scan, video, staging, replacement, rename, merge, undo, cancel, force rescan."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        db_path = tmp_dir / "fv_full.db"
        out_dir = tmp_dir / "Library"
        inbox_dir = tmp_dir / "Inbox"
        inbox_dir.mkdir(parents=True)
        donot_dir = out_dir / "DoNot_Scan"
        donot_dir.mkdir(parents=True)

        face1 = _save_astronaut_face(inbox_dir / "astro_1.jpg")
        img_astro = Image.open(face1)
        face2 = inbox_dir / "astro_2.jpg"
        img_astro.save(face2, format="JPEG", quality=85)
        replacement_copy = tmp_dir / "replacement_astro.jpg"
        img_astro.save(replacement_copy, format="JPEG", quality=92)

        no_face = _save_blank_image(inbox_dir / "landscape.jpg")
        corrupt = inbox_dir / "corrupt.jpg"
        corrupt.write_bytes(b"not-a-valid-image-bytes")

        secret_file = _save_astronaut_face(donot_dir / "private.jpg")
        sneaky_link = tmp_dir / "link_to_donot"
        os.symlink(donot_dir, sneaky_link)
        video_file = _save_test_video(face1, inbox_dir / "clip.mp4")

        proc, port, _ = _spawn_rust_backend(db_path, standalone_env=True)
        try:
            c, cfg = _req(
                port,
                "PATCH",
                "/config",
                body={
                    "settings": {
                        "output_dir": str(out_dir),
                        "threshold_preset": "normal",
                        "scan_depth": "all",
                    }
                },
            )
            assert c == 200 and cfg["settings"]["output_dir"] == str(out_dir)

            c, _ = _req(
                port,
                "PATCH",
                "/folders",
                body={"watchedFolders": [str(inbox_dir)], "excludeFolders": []},
            )
            assert c == 200
            c, fld = _req(port, "GET", "/folders")
            assert c == 200 and fld["watchedFolders"] == [str(inbox_dir)]

            # Reject overlapping watched/output folders
            c, _ = _req(
                port,
                "PATCH",
                "/folders",
                body={"watchedFolders": [str(out_dir)], "excludeFolders": []},
            )
            assert c == 400

            # Reject scanning DoNot_Scan directly or via symlink
            c, d = _req(port, "POST", "/operations/scan", body={"paths": [str(donot_dir)]})
            assert c == 400 and "forbidden" in d["message"].lower()
            c, d = _req(port, "POST", "/operations/scan", body={"paths": [str(sneaky_link)]})
            assert c == 400 and "forbidden" in d["message"].lower()

            # Scan inbox (face1, face2, no_face, corrupt, video)
            c, op = _req(port, "POST", "/operations/scan", body={"paths": [str(inbox_dir)]})
            assert c == 202, op
            done = _poll_op(port, op["id"], timeout=90.0)
            print(f"[SCAN 1] {done['statusMessage']}")
            assert done["finished"] is True
            assert done["errors"] == 1
            assert done["noFace"] == 1
            assert done["ingested"] == 4
            assert (out_dir / "No_Face" / "landscape.jpg").is_file()
            assert (out_dir / "Unknown" / "astro_1.jpg").is_file()
            assert (out_dir / "Unknown" / "astro_2.jpg").is_file()
            assert (out_dir / "Unknown" / "clip.mp4").is_file()
            assert secret_file.is_file()

            # Cancel already-finished operation returns success=False cleanly
            c, cancel_done = _req(port, "POST", f"/operations/{op['id']}/cancel")
            assert c == 200 and cancel_done["success"] is False

            # Staging should have unidentified_group with preview
            c, stg = _req(port, "GET", "/staging?filterType=all&limit=50&offset=0")
            assert c == 200 and stg["total"] >= 1
            group_item = next(
                (i for i in stg["items"] if i["itemType"] == "unidentified_group"), None
            )
            assert group_item is not None
            payload = json.loads(group_item["payloadJson"])
            assert payload["preview_path"] and Path(payload["preview_path"]).is_file()
            assert payload["member_count"] >= 2

            # Test replacement check & attach on unresolved staging item
            c, rep_chk = _req(
                port,
                "POST",
                f"/staging/{group_item['id']}/replacement/check",
                body={"replacementPath": str(replacement_copy)},
            )
            assert c == 200 and rep_chk["accepted"] is True and rep_chk["distance"] <= 0.30
            c, rep_att = _req(
                port,
                "POST",
                f"/staging/{group_item['id']}/replacement",
                body={"replacementPath": str(replacement_copy), "confirmed": False},
            )
            assert c == 200 and rep_att["success"] is True

            # Resolve staging item -> create person "Astronaut" -> files move to Library/Astronaut/
            c, res = _req(
                port,
                "POST",
                "/staging/resolve",
                body={"stagingIds": [group_item["id"]], "resolution": "create:Astronaut"},
            )
            assert c == 200 and res["success"] is True
            assert (out_dir / "Astronaut" / "astro_1.jpg").is_file()
            assert (out_dir / "Astronaut" / "astro_2.jpg").is_file()
            assert not (out_dir / "Unknown" / "astro_1.jpg").exists()

            # Resolved staging item rejects further replacement
            c, _ = _req(
                port,
                "POST",
                f"/staging/{group_item['id']}/replacement",
                body={"replacementPath": str(replacement_copy), "confirmed": True},
            )
            assert c == 400

            # Persons list, threshold update, Unicode rename, case-only rename
            c, persons = _req(port, "GET", "/persons")
            assert c == 200 and len(persons["items"]) == 1
            p1 = persons["items"][0]
            assert p1["name"] == "Astronaut"
            assert p1["sampleCount"] >= 2
            assert len(p1["faces"]) >= 2

            c, _ = _req(
                port,
                "PATCH",
                f"/persons/{p1['id']}",
                body={"name": "Nguyễn Thảo", "customThreshold": 0.42},
            )
            assert c == 200
            assert (out_dir / "Nguyễn Thảo" / "astro_1.jpg").is_file()
            assert not (out_dir / "Astronaut").exists()

            c, _ = _req(port, "PATCH", f"/persons/{p1['id']}", body={"name": "nguyễn thảo"})
            assert c == 200
            assert (out_dir / "nguyễn thảo" / "astro_1.jpg").is_file()

            # Create 2nd person, composite preview & apply, undo-batch, direct /persons/merge, undo-batch
            c, _ = _req(port, "POST", "/persons", body={"name": "SecondPerson", "samplePath": ""})
            assert c == 200
            c, persons = _req(port, "GET", "/persons")
            p2 = next(p for p in persons["items"] if p["name"] == "SecondPerson")

            c, prev = _req(
                port,
                "POST",
                "/operations/composite/preview",
                body={
                    "actionType": "merge_persons",
                    "sourcePersonId": p2["id"],
                    "targetPersonId": p1["id"],
                    "targetIds": [],
                    "requestId": "batch-merge-1",
                },
            )
            assert c == 200 and prev["allowed"] is True

            c, _ = _req(
                port,
                "POST",
                "/operations/composite/apply",
                body={
                    "actionType": "merge_persons",
                    "sourcePersonId": p2["id"],
                    "targetPersonId": p1["id"],
                    "targetIds": [],
                    "requestId": "batch-merge-1",
                },
            )
            assert c == 200

            c, undo_res = _req(port, "POST", "/events/undo-batch", body={"batchId": "batch-merge-1"})
            assert c == 200 and undo_res["success"] is True

            # Direct POST /persons/merge
            c, mres = _req(
                port,
                "POST",
                "/persons/merge",
                body={
                    "sourcePersonId": p2["id"],
                    "targetPersonId": p1["id"],
                    "batchId": "batch-merge-2",
                },
            )
            assert c == 200 and mres["success"] is True
            c, _ = _req(port, "POST", "/events/undo-batch", body={"batchId": "batch-merge-2"})
            assert c == 200

            # Delete SecondPerson
            c, _ = _req(port, "DELETE", f"/persons/{p2['id']}")
            assert c == 200

            # Auto-classify & Refinement
            c, ac = _req(port, "POST", "/staging/auto-classify")
            assert c == 200 and ac["success"] is True

            c, ref_op = _req(port, "POST", "/operations/refinement", body={"maxCandidates": 500})
            assert c == 202
            ref_done = _poll_op(port, ref_op["id"], timeout=30.0)
            assert ref_done["finished"] is True and ref_done["errors"] == 0

            # Dashboard & Events & single-event undo
            c, dash = _req(port, "GET", "/dashboard")
            assert c == 200
            assert dash["totalPhotos"] >= 4
            assert dash["activePersons"] == 1
            assert dash["corruptPhotos"] == 1
            assert "MB" in dash["dbSizeBytes"]

            c, evs = _req(port, "GET", "/events?filterActor=user&limit=50&offset=0")
            assert c == 200 and evs["total"] > 0
            thresh_ev = next(
                (e for e in evs["items"] if e["eventType"] == "user_correction"), None
            )
            assert thresh_ev is not None
            c, u_single = _req(port, "POST", f"/events/{thresh_ev['eventId']}/undo")
            assert c == 200 and u_single["success"] is True

            # Test GET /media/thumbnail (including HEIC-extension ffmpeg decode + DoNot_Scan block + auth)
            from urllib.parse import urlencode
            from urllib.request import Request as RawReq, urlopen as raw_open

            heic_probe = tmp_dir / "probe.heic"
            _save_astronaut_face(heic_probe)
            qs = urlencode({"path": str(heic_probe), "maxDim": 160})
            req = RawReq(
                f"http://127.0.0.1:{port}/media/thumbnail?{qs}",
                headers={"X-FaceVault-Token": "test-launch-token-1234"},
            )
            with raw_open(req, timeout=15) as resp:
                assert resp.status == 200
                assert resp.headers.get("Content-Type") == "image/jpeg"
                thumb_bytes = resp.read()
                assert thumb_bytes[:2] == b"\xff\xd8"  # valid JPEG magic

            # DoNot_Scan thumbnail request must be rejected with 400
            qs_bad = urlencode({"path": str(secret_file), "maxDim": 160})
            c_bad, d_bad = _req(port, "GET", f"/media/thumbnail?{qs_bad}")
            assert c_bad == 400 and "forbidden" in d_bad["message"].lower()

            # Force rescan over Library keeps DoNot_Scan untouched and finishes cleanly
            c, fop = _req(
                port,
                "POST",
                "/operations/scan",
                body={"paths": [str(out_dir)], "forceReprocess": True},
            )
            assert c == 202
            fdone = _poll_op(port, fop["id"], timeout=90.0)
            print(f"[FORCE RESCAN] {fdone['statusMessage']}")
            assert fdone["finished"] is True and fdone["errors"] == 0
            assert secret_file.is_file()

            c, _ = _req(port, "POST", "/backend/shutdown")
            assert c == 200
            assert proc.wait(timeout=5) == 0
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)

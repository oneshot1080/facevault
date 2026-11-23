"""Loopback HTTP/1.1 Keep-Alive client talking to the FaceVault backend (stdlib-only, zero third-party deps)."""
from __future__ import annotations

import http.client
import json
import threading
from typing import Any, Iterable
from urllib.parse import urlencode, urlsplit

from facevault_ui.services.contracts import (
    ActionResult,
    AutoClassifyResult,
    BackendException,
    CompositeActionPreview,
    ConfigResponse,
    DashboardData,
    EventLogListResponse,
    FoldersResponse,
    GpuBenchmarkResponse,
    HealthResponse,
    OperationDto,
    PersonsList,
    StagingListResponse,
    StagingReplacementCheck,
)


class HttpBackendClient:
    """Authenticated HTTP/1.1 Keep-Alive client for FaceVault's loopback server.

    Uses one persistent ``http.client.HTTPConnection`` per calling thread so rapid
    thumbnail and API requests reuse loopback sockets without per-request TCP handshake
    overhead.
    """

    def __init__(self, base_url: str, launch_token: str, timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.launch_token = launch_token
        self.timeout = timeout
        parsed = urlsplit(self.base_url)
        self._scheme = (parsed.scheme or "http").lower()
        self._host = parsed.hostname or "127.0.0.1"
        self._port = parsed.port or (443 if self._scheme == "https" else 80)
        self._base_path = parsed.path.rstrip("/")
        self._local = threading.local()
        self._conn_lock = threading.Lock()
        self._all_conns: set[http.client.HTTPConnection] = set()

    def _get_connection(self, timeout: float) -> http.client.HTTPConnection:
        conn: http.client.HTTPConnection | None = getattr(self._local, "conn", None)
        if conn is not None:
            conn.timeout = timeout
            if conn.sock is not None:
                try:
                    conn.sock.settimeout(timeout)
                except OSError:
                    pass
            return conn
        if self._scheme == "https":
            conn = http.client.HTTPSConnection(self._host, self._port, timeout=timeout)
        else:
            conn = http.client.HTTPConnection(self._host, self._port, timeout=timeout)
        self._local.conn = conn
        with self._conn_lock:
            self._all_conns.add(conn)
        return conn

    def _drop_thread_connection(self) -> None:
        conn: http.client.HTTPConnection | None = getattr(self._local, "conn", None)
        self._local.conn = None
        if conn is not None:
            with self._conn_lock:
                self._all_conns.discard(conn)
            try:
                conn.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._conn_lock:
            conns = list(self._all_conns)
            self._all_conns.clear()
        self._local.conn = None
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass

    def _request_raw(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, str, bytes]:
        target_path = f"{self._base_path}{path}" if self._base_path else path
        headers = {
            "X-FaceVault-Token": self.launch_token,
            "Connection": "keep-alive",
        }
        body: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")

        eff_timeout = timeout if timeout is not None else self.timeout
        last_exc: Exception | None = None

        # Retry once transparently if a previously pooled keep-alive socket was closed by the server.
        for attempt in range(2):
            conn = self._get_connection(eff_timeout)
            was_reused = conn.sock is not None
            try:
                conn.request(method, target_path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                status = resp.status
                reason = str(resp.reason or "")
                if resp.will_close:
                    self._drop_thread_connection()
                return status, reason, raw
            except (
                http.client.RemoteDisconnected,
                http.client.BadStatusLine,
                http.client.CannotSendRequest,
                ConnectionResetError,
                BrokenPipeError,
            ) as exc:
                self._drop_thread_connection()
                last_exc = exc
                if attempt == 0 and was_reused:
                    continue
                raise BackendException("transport_error", str(exc)) from exc
            except (http.client.HTTPException, TimeoutError, OSError) as exc:
                self._drop_thread_connection()
                raise BackendException("transport_error", str(exc)) from exc

        raise BackendException("transport_error", str(last_exc or "connection failed"))

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        status, reason, raw = self._request_raw(method, path, payload=payload, timeout=timeout)
        ok = 200 <= status < 300
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, ValueError) as exc:
            if ok:
                raise BackendException("invalid_response", "Backend returned non-JSON payload") from exc
            text = raw.decode("utf-8", errors="replace")
            raise BackendException("http_error", f"HTTP {status}: {text}") from exc

        if not ok:
            code = str(data.get("code", f"http_{status}")) if isinstance(data, dict) else "http_error"
            msg = str(data.get("message", reason)) if isinstance(data, dict) else str(data)
            raise BackendException(code, msg)

        if not isinstance(data, dict):
            raise BackendException("invalid_response", "Expected JSON object from backend")
        return data

    def get_media_thumbnail(self, path: str, max_dim: int = 512, timeout: float = 15.0) -> bytes:
        """Fetch a backend-decoded, aspect-preserved JPEG thumbnail for any supported image/video."""
        qs = urlencode({"path": path, "maxDim": max(16, min(4096, int(max_dim)))})
        status, reason, raw = self._request_raw("GET", f"/media/thumbnail?{qs}", timeout=timeout)
        if 200 <= status < 300 and raw:
            return raw
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            data = {}
        code = str(data.get("code", f"http_{status}")) if isinstance(data, dict) else "http_error"
        msg = str(data.get("message", reason)) if isinstance(data, dict) else f"HTTP {status}"
        raise BackendException(code, msg)

    # Health & lifecycle
    def ping(self, timeout: float = 3.0) -> HealthResponse:
        return HealthResponse.from_dict(self._request("GET", "/health", timeout=timeout))

    def shutdown(self, timeout: float = 3.0) -> ActionResult:
        return ActionResult.from_dict(self._request("POST", "/backend/shutdown", timeout=timeout))

    # Dashboard & config
    def get_dashboard(self) -> DashboardData:
        return DashboardData.from_dict(self._request("GET", "/dashboard"))

    def get_config(self) -> ConfigResponse:
        return ConfigResponse.from_dict(self._request("GET", "/config"))

    def update_config(self, settings: dict[str, str]) -> ConfigResponse:
        return ConfigResponse.from_dict(
            self._request("PATCH", "/config", payload={"settings": dict(settings)})
        )

    def get_folders(self) -> FoldersResponse:
        return FoldersResponse.from_dict(self._request("GET", "/folders"))

    def update_folders(self, watched_folders: list[str], exclude_folders: list[str]) -> ActionResult:
        return ActionResult.from_dict(
            self._request(
                "PATCH",
                "/folders",
                payload={
                    "watchedFolders": list(watched_folders),
                    "excludeFolders": list(exclude_folders),
                },
            )
        )

    # Persons & enrollment
    def get_persons(self) -> PersonsList:
        return PersonsList.from_dict(self._request("GET", "/persons"))

    def sync_library(self) -> ActionResult:
        return ActionResult.from_dict(self._request("POST", "/persons/sync-library", timeout=180.0))

    def create_person(self, name: str, sample_path: str) -> ActionResult:
        return ActionResult.from_dict(
            self._request("POST", "/persons", payload={"name": name, "samplePath": sample_path})
        )

    def enroll_person(
        self,
        *,
        name: str | None = None,
        sample_paths: list[str] | None = None,
        face_ids: list[int] | None = None,
        person_id: int | None = None,
    ) -> ActionResult:
        body: dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if sample_paths:
            body["samplePaths"] = list(sample_paths)
        if face_ids:
            body["faceIds"] = [int(fid) for fid in face_ids]
        path = f"/persons/{person_id}/enroll" if person_id is not None else "/persons/enroll"
        return ActionResult.from_dict(self._request("POST", path, payload=body, timeout=120.0))

    def rename_person(self, person_id: int, new_name: str) -> ActionResult:
        return ActionResult.from_dict(
            self._request("PATCH", f"/persons/{person_id}", payload={"name": new_name})
        )

    def update_person_threshold(self, person_id: int, threshold: float) -> ActionResult:
        return ActionResult.from_dict(
            self._request("PATCH", f"/persons/{person_id}", payload={"customThreshold": float(threshold)})
        )

    def add_sample(self, person_id: int, sample_path: str) -> ActionResult:
        return ActionResult.from_dict(
            self._request(
                "POST",
                f"/persons/{person_id}/samples",
                payload={"samplePath": sample_path},
                timeout=60.0,
            )
        )

    def delete_person(self, person_id: int) -> ActionResult:
        return ActionResult.from_dict(self._request("DELETE", f"/persons/{person_id}"))

    def merge_persons(self, source_person_id: int, target_person_id: int, batch_id: str = "") -> ActionResult:
        return ActionResult.from_dict(
            self._request(
                "POST",
                "/persons/merge",
                payload={
                    "sourcePersonId": int(source_person_id),
                    "targetPersonId": int(target_person_id),
                    "batchId": batch_id,
                },
            )
        )

    # Staging
    def get_staging_items(
        self,
        filter_type: str = "all",
        tags: Iterable[str] | None = None,
        tag_mode: str = "all",
        source_state: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> StagingListResponse:
        params: list[tuple[str, str]] = [
            ("filterType", filter_type or "all"),
            ("tagMode", tag_mode or "all"),
            ("sourceState", source_state or ""),
            ("limit", str(limit)),
            ("offset", str(offset)),
        ]
        for tag in (tags or ()):
            if tag:
                params.append(("tag", tag))
        qs = urlencode(params)
        return StagingListResponse.from_dict(self._request("GET", f"/staging?{qs}"))

    def resolve_staging_item(self, staging_id: int, resolution: str) -> ActionResult:
        return self.resolve_staging_items([staging_id], resolution)

    def resolve_staging_items(self, staging_ids: list[int], resolution: str) -> ActionResult:
        return ActionResult.from_dict(
            self._request(
                "POST",
                "/staging/resolve",
                payload={"stagingIds": [int(i) for i in staging_ids], "resolution": resolution},
                timeout=60.0,
            )
        )

    def approve_merge_suggestion(self, staging_id: int) -> ActionResult:
        return ActionResult.from_dict(self._request("POST", f"/staging/{staging_id}/approve"))

    def dismiss_merge_suggestion(self, staging_id: int) -> ActionResult:
        return ActionResult.from_dict(self._request("POST", f"/staging/{staging_id}/dismiss"))

    def approve_all_merge_suggestions(self) -> ActionResult:
        return ActionResult.from_dict(self._request("POST", "/staging/approve-all", timeout=120.0))

    def check_staging_replacement(self, staging_id: int, replacement_path: str) -> StagingReplacementCheck:
        return StagingReplacementCheck.from_dict(
            self._request(
                "POST",
                f"/staging/{staging_id}/replacement/check",
                payload={"replacementPath": replacement_path},
                timeout=60.0,
            )
        )

    def attach_staging_replacement(
        self,
        staging_id: int,
        replacement_path: str,
        confirmed: bool,
    ) -> ActionResult:
        return ActionResult.from_dict(
            self._request(
                "POST",
                f"/staging/{staging_id}/replacement",
                payload={"replacementPath": replacement_path, "confirmed": bool(confirmed)},
                timeout=60.0,
            )
        )

    def auto_classify_staging(self) -> AutoClassifyResult:
        return AutoClassifyResult.from_dict(
            self._request("POST", "/staging/auto-classify", timeout=120.0)
        )

    # Events & audit
    def get_event_log(self, filter_actor: str = "all", limit: int = 100, offset: int = 0) -> EventLogListResponse:
        qs = urlencode({"filterActor": filter_actor, "limit": limit, "offset": offset})
        return EventLogListResponse.from_dict(self._request("GET", f"/events?{qs}"))

    def get_audit_logs(self, limit: int = 100, offset: int = 0) -> EventLogListResponse:
        return self.get_event_log("all", limit=limit, offset=offset)

    def undo(self, event_id: int) -> ActionResult:
        return ActionResult.from_dict(self._request("POST", f"/events/{event_id}/undo"))

    def undo_batch(self, batch_id: str) -> ActionResult:
        return ActionResult.from_dict(
            self._request("POST", "/events/undo-batch", payload={"batchId": batch_id})
        )

    # Operations
    def start_scan(self, paths: list[str], force_reprocess: bool = False) -> OperationDto:
        return OperationDto.from_dict(
            self._request(
                "POST",
                "/operations/scan",
                payload={"paths": list(paths), "forceReprocess": bool(force_reprocess)},
            )
        )

    def start_refinement(
        self,
        *,
        max_candidates: int | None = None,
        request_id: str | None = None,
        since_unix: float | None = None,
    ) -> OperationDto:
        payload: dict[str, Any] = {}
        if max_candidates is not None:
            payload["maxCandidates"] = int(max_candidates)
        if request_id is not None:
            payload["requestId"] = request_id
        if since_unix is not None:
            payload["sinceUnix"] = float(since_unix)
        return OperationDto.from_dict(self._request("POST", "/operations/refinement", payload=payload))

    def get_operation(self, operation_id: str) -> OperationDto:
        return OperationDto.from_dict(self._request("GET", f"/operations/{operation_id}"))

    def cancel_operation(self, operation_id: str) -> ActionResult:
        return ActionResult.from_dict(self._request("POST", f"/operations/{operation_id}/cancel"))

    def assign_faces(
        self,
        face_ids: Iterable[int],
        person_id: int = 0,
        subcluster_id: int = 0,
        request_id: str = "",
    ) -> ActionResult:
        return ActionResult.from_dict(
            self._request(
                "POST",
                "/operations/faces/assign",
                payload={
                    "faceIds": [int(f) for f in face_ids],
                    "personId": int(person_id),
                    "subclusterId": int(subcluster_id),
                    "requestId": request_id,
                },
            )
        )

    def preview_composite_action(
        self,
        action_type: str,
        source_person_id: int = 0,
        target_person_id: int = 0,
        target_ids: list[int] | None = None,
        request_id: str = "",
    ) -> CompositeActionPreview:
        return CompositeActionPreview.from_dict(
            self._request(
                "POST",
                "/operations/composite/preview",
                payload={
                    "actionType": action_type,
                    "sourcePersonId": int(source_person_id),
                    "targetPersonId": int(target_person_id),
                    "targetIds": [int(x) for x in (target_ids or [])],
                    "requestId": request_id,
                },
            )
        )

    def apply_composite_action(
        self,
        action_type: str,
        source_person_id: int = 0,
        target_person_id: int = 0,
        target_ids: list[int] | None = None,
        request_id: str = "",
    ) -> ActionResult:
        return ActionResult.from_dict(
            self._request(
                "POST",
                "/operations/composite/apply",
                payload={
                    "actionType": action_type,
                    "sourcePersonId": int(source_person_id),
                    "targetPersonId": int(target_person_id),
                    "targetIds": [int(x) for x in (target_ids or [])],
                    "requestId": request_id,
                },
            )
        )

    def run_gpu_benchmark(self) -> GpuBenchmarkResponse:
        return GpuBenchmarkResponse.from_dict(
            self._request("POST", "/operations/gpu-benchmark", timeout=120.0)
        )

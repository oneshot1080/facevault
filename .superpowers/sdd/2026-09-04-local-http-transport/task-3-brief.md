### Task 3: Replace streaming scan/refinement calls with a bounded in-memory operation record

**Files:**
- Modify: `backend/facevault/service/backend_api.py`
- Modify: `backend/facevault/service/http_server.py`
- Delete: `backend/facevault/service/grpc_server.py`
- Delete/replace: `backend/tests/test_grpc_ingest.py`
- Create: `backend/tests/test_http_operations.py`

**Interfaces:**
- `BackendApi.start_scan(paths: list[str], force_reprocess: bool = False) -> dict`
- `BackendApi.start_refinement(max_candidates: int | None = None, request_id: str | None = None, since_unix: int | float | None = None) -> dict`
- `BackendApi.get_operation(operation_id: str) -> dict`
- `BackendApi.cancel_operation(operation_id: str) -> dict`
- An operation record is stored in memory (`self._operations: dict[str, dict]`, protected by `self._operations_lock: threading.Lock`). Records last for process lifetime.
- Operation snapshot format (`OperationDto`):
  ```json
  {
    "id": "<uuid-string>",
    "kind": "scan" | "refinement",
    "running": bool,
    "finished": bool,
    "cancelled": bool,
    "total": int,
    "processed": int,
    "ingested": int,
    "skipped": int,
    "moved": int,
    "errors": int,
    "currentFile": str,
    "statusMessage": str
  }
  ```
- Long-running scan/refinement runs in a background daemon thread (`threading.Thread(daemon=True)`).
- Scan mutual exclusion: Only one scan may run at a time. If a scan is already running, `start_scan` raises `ValidationError("A scan is already running.")` (matching legacy behavior).
- Cancel: `cancel_operation(operation_id)` sets the operation's `cancel_event` (`threading.Event`).
- HTTP endpoints:
  - `POST /operations/scan` -> returns `202`, `OperationDto`
  - `POST /operations/refinement` -> returns `202`, `OperationDto`
  - `GET /operations/{id}` -> returns `200`, `OperationDto` (or 404 if not found)
  - `POST /operations/{id}/cancel` -> returns `200`, `{"success": bool, "message": str}` (or 404 if not found)
- Confidentiality: Ordinary queries or server logs never disclose media/library paths.
- Removal: All remaining functions in `grpc_server.py` (`is_excluded`, `_parse_scan_depth`, `_iter_scan_files`, scan/refinement logic) are extracted into `backend_api.py`. `grpc_server.py` is deleted.

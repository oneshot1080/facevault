# Task 3 report — bounded in-memory operation polling for scan and refinement

## Implementation

- Extracted scan and refinement orchestration from `backend/facevault/service/grpc_server.py` into `backend/facevault/service/backend_api.py`.
- Added an in-memory operation store (`self._operations: dict[str, dict]`, protected by `self._operations_lock: threading.Lock`, with `self._cancel_events: dict[str, threading.Event]` and `self._operation_threads: dict[str, threading.Thread]`).
- Implemented `start_scan(paths, force_reprocess)`, `start_refinement(max_candidates, request_id, since_unix)`, `get_operation(operation_id)`, `cancel_operation(operation_id)`, and `shutdown(wait_timeout)`.
- Reused daemon threads (`threading.Thread(daemon=True)`) for long-running scan and refinement background execution.
- Enforced mutual exclusion for scans: if an active scan is running, `start_scan` raises `ValidationError("A scan is already running.")` mapping to HTTP 400.
- Implemented cancellation via `cancel_operation(operation_id)` which triggers the operation's `threading.Event`, immediately updating the record to `cancelled=True`.
- Reused `StagingAllocationService` for truthful media organization and compensation.
- Updated `backend/facevault/service/http_server.py`:
  - `POST /operations/scan`: accepts `paths: list[str]`, optional `forceReprocess: bool`, returns HTTP 202 + `OperationDto`.
  - `POST /operations/refinement`: accepts optional `maxCandidates: int`, `requestId: str`, `sinceUnix: int|float`, returns HTTP 202 + `OperationDto`.
  - `GET /operations/{id}`: returns HTTP 200 + `OperationDto` (or HTTP 404 with standard error object).
  - `POST /operations/{id}/cancel`: returns HTTP 200 + `{"success": bool, "message": str}` (or HTTP 404).
  - Wired `HttpServerController.shutdown` to invoke `BackendApi.shutdown` to signal cancellation to any running operations and cleanly await completion within the graceful shutdown window.
- Fully deleted `backend/facevault/service/grpc_server.py` and `backend/tests/test_grpc_ingest.py`.
- Preserved `_parse_scan_depth`, `_iter_scan_files`, and `is_excluded` unit tests in `backend/tests/test_http_operations.py`.

## Operation DTO format

All 13 fields are returned in exact camelCase JSON format:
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

## Files

- Modified: `backend/facevault/service/backend_api.py`
- Modified: `backend/facevault/service/http_server.py`
- Created: `backend/tests/test_http_operations.py`
- Deleted: `backend/facevault/service/grpc_server.py`
- Deleted: `backend/tests/test_grpc_ingest.py`

## RED evidence

Initial run of `backend/tests/test_http_operations.py` failed during collection as expected before extraction:

```text
ImportError while importing test module 'D:\python\facevault\backend\tests\test_http_operations.py'.
E   ImportError: cannot import name '_iter_scan_files' from 'facevault.service.backend_api' (D:\python\facevault\backend\facevault\service\backend_api.py)
1 error in 0.31s
```

## GREEN and validation evidence

- Operations test suite (`tests/test_http_operations.py`):
  `17 passed in 37.17s`.
- Operations and related verification suites (`tests/test_http_operations.py tests/test_http_resources.py tests/test_http_transport.py tests/test_ingestion_service.py tests/test_refinement_service.py tests/test_refinement_scheduler.py`):
  `59 passed in 44.28s`.
- `python -m py_compile` passed with 0 errors on all modified files (`backend_api.py`, `http_server.py`, `test_http_operations.py`).
- `git diff --check` passed with 0 errors.
- `detect_changes` passed with risk level `medium` (2 files, 9 symbols, 1 affected execution flow `_do_post -> _send_json`).
- Absence of media path disclosure verified in logs and status messages.
- Protected user directories (`.pytest-audit/`, `.pytest-tmp-e2e-gap/`, `.pytest-tmp-full-gap/`, `backend/.pytest_tmp/`) remained untouched.

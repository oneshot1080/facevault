# Task 2 report — synchronous JSON resource routes

## Implementation

- Added one concrete, transport-independent `BackendApi`. It owns the extracted configuration, dashboard, folder, person, staging, event/undo, composite action, face assignment, and GPU benchmark behavior. Public methods accept primitive Python values and return JSON-safe camel-case DTO dictionaries.
- Kept business rules in the extracted façade: transactions and rollback, `UnitOfWork`, event creation, media compensation, `InferenceEngineCache`, `StagingAllocationService`, staging preview/replacement handling, split application, and allocation completion/rollback remain outside the HTTP adapter.
- Expanded the authenticated standard-library server with every synchronous route in the approved contract. The adapter only matches paths, decodes and validates route/query/body values, maps typed exceptions to exact JSON errors, and invokes `BackendApi`.
- Kept `/health` transport-owned and made bodyless `POST /backend/shutdown` return before scheduling the controller's normal graceful stop.
- Rejected non-standard JSON numeric constants such as `NaN`, validated positive route identifiers and paging values at the boundary, and kept token/request paths/media paths out of logs.
- Removed all synchronous gRPC handler copies and the executable gRPC server/registration path. Per the controller ruling, `grpc_server.py` remains temporarily as non-runnable source containing only scan/refinement behavior for Task 3; production code no longer launches or registers it.
- Left `ResetDatabase`, the 3D visualizer, and EER unsupported with no HTTP routes.

## HTTP contract covered

- `GET /dashboard`, `/config`, `/folders`, `/persons`, `/staging`, and `/events`.
- `PATCH /config`, `/folders`, and `/persons/{id}`.
- `POST /persons`, `/persons/{id}/samples`, `/persons/merge`, `/staging/resolve`, `/staging/{id}/replacement/check`, `/staging/{id}/replacement`, `/events/{id}/undo`, `/events/undo-batch`, `/operations/faces/assign`, `/operations/composite/preview`, `/operations/composite/apply`, `/operations/gpu-benchmark`, and `/backend/shutdown`.
- `DELETE /persons/{id}`.
- Finite staging/event pages include `items`, `limit`, `offset`, and a `total` computed before paging.

## Files

- Added `backend/facevault/service/backend_api.py`.
- Updated `backend/facevault/service/http_server.py`.
- Reduced `backend/facevault/service/grpc_server.py` to non-runnable Task 3 scan/refinement source.
- Added `backend/tests/test_http_resources.py`.
- Updated `backend/tests/test_grpc_ingest.py` to retain refinement-empty coverage and verify scan errors do not disclose media paths.
- Updated `backend/tests/test_production_model_e2e.py` to exercise `BackendApi.merge_persons` instead of the removed synchronous gRPC handler.
- Deleted superseded `backend/tests/test_grpc_persons.py`, `backend/tests/test_grpc_spec.py`, and `backend/tests/test_grpc_staging.py` after equivalent HTTP coverage passed.

## Impact analysis

- All eleven required extraction targets — `GetConfig`, `UpdateConfig`, `GetDashboard`, `GetStagingItems`, `ResolveStagingItems`, `GetPersons`, `MergePersons`, `GetEventLog`, `Undo`, `GetFolders`, and `RunGpuBenchmark` — were LOW: one direct caller, zero affected processes, zero affected modules each.
- Additional extracted legacy methods/helpers were checked before editing. No result was HIGH or CRITICAL. The enclosing `PhotoManagementServicer` was MEDIUM (six direct callers, zero processes); `_get_engines` was MEDIUM (five direct callers, two processes); `serve_http` was MEDIUM (five direct callers, zero processes, one module).
- Review fixes were also checked: `_read_json` was LOW (one direct caller, one flow), legacy `CreatePerson` was LOW (one direct caller, zero flows), and `IngestPhotos` was LOW (one direct caller, zero flows).

## RED evidence

Initial converted contract run, before implementation (workspace-local base temp was used because the requested `D:\tmp` path was denied by this sandbox):

```text
C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest tests/test_http_resources.py tests/test_event_log_contract.py -q -p no:cacheprovider --basetemp D:\python\facevault\backend\.pytest_tmp\task2-red
16 failed, 2 passed
```

The failures were the expected missing-route/404 contract failures. The first implementation checkpoint was still red (`12 passed, 6 failed`) because route IDs had no parser and the undo test incorrectly sent an empty JSON object to a bodyless route.

Strict-JSON characterization:

```text
... pytest tests/test_http_resources.py::test_boundary_and_internal_failures_use_standard_error_objects -q ...
FAILED: expected 400, received 200 for customThreshold: NaN
1 failed in 0.58s
```

Legacy create-person preservation characterization:

```text
... pytest tests/test_http_resources.py::test_create_person_preserves_no_face_sample_behavior -q ...
FAILED: expected 200, received 400
1 failed in 1.40s
```

Scan-log confidentiality characterization:

```text
... pytest tests/test_grpc_ingest.py::test_scan_failure_log_does_not_disclose_media_path -q ...
FAILED: captured log contained the private media path
1 failed in 0.79s
```

## GREEN and validation evidence

- Initial converted HTTP/event contract: `18 passed in 5.50s`.
- Required Task 2 suite after extraction: `43 passed in 7.48s`.
- Strict-JSON characterization after parser fix: `1 passed in 0.50s`.
- Create-person preservation characterization after restoring the legacy branch: `1 passed in 0.84s`.
- Required Task 2 suite after both review fixes: `44 passed in 10.48s`.
- Scan-log confidentiality characterization after redaction: `1 passed in 0.63s`.
- Final post-review run (required Task 2 suite plus the scan-log regression):

  ```text
  C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest tests/test_http_resources.py tests/test_event_log_contract.py tests/test_staging_allocation_service.py tests/test_grpc_ingest.py::test_scan_failure_log_does_not_disclose_media_path -q -p no:cacheprovider --basetemp D:\python\facevault\backend\.pytest_tmp\task2-final-post-review
  45 passed in 8.71s
  ```

- Focused transport/retained-source/production-model regression: `19 passed, 1 skipped in 251.77s`.
- Full backend regression before the final log-only redaction:

  ```text
  C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest -q -p no:cacheprovider --basetemp C:\Users\Admin\AppData\Local\Temp\pytest-facevault-task2-final
  185 passed, 1 skipped, 1 warning in 278.86s
  ```

  The only warning is the pre-existing SQLAlchemy identity-map warning at `tests/test_rescan_service.py:115`. The final log-only change was then covered by the dedicated regression and the 45-test post-review run above.

- `python -m py_compile` passed for `backend_api.py`, `http_server.py`, and retained `grpc_server.py`.
- `git diff --cached --check` passed.
- Static searches confirmed `BackendApi` imports no gRPC/protobuf/request/context types, `grpc_server.py` contains none of the moved synchronous overrides and no runnable `serve()`/registration block, and no unsupported reset/3D/EER HTTP route exists.

## GitNexus detect_changes review

- Final staged `detect_changes(repo="facevault", scope="staged")` reported 111 changed symbols, 28 affected flows, six indexed changed files, and aggregate CRITICAL risk.
- This severity is caused by the intentionally large façade extraction/removal, not an out-of-scope dependency. Every reported file/symbol belongs to the HTTP façade/adapter, the temporary scan/refinement source, or converted tests.
- The apparent scan/refinement flow changes were investigated. AST comparison showed `TriggerRefinement`, `GetOperationProgress`, `GetScanProgress`, `StopScan`, `_parse_scan_depth`, `_update_scan_state`, `_scan_progress`, and `_get_engines` unchanged. `IngestPhotos`, `is_excluded`, and `_iter_scan_files` differ only by local variable/import consolidation plus the explicitly tested log redaction. GitNexus context also showed the surprising deep flow names are transitive graph fan-out, while the changed method remains their entry step.
- GitNexus incremental refresh twice encountered its known inconsistent FTS index. A forced rebuild succeeded before the final detect (`3,446 nodes`, `7,656 edges`, `304 clusters`, `199 flows`).

## Self-review

- Route and DTO names match the approved camel-case table; all mutation responses use the action-result shape and all errors use the exact `code`/`message` object.
- Authentication still runs before method dispatch, and the HTTP adapter logs only exception types, never tokens, request paths, or payload/media values.
- List totals are computed before limits/offsets. Query fields, JSON object fields, booleans, integer lists, numeric values, and route IDs are validated before business invocation.
- Allocation completion happens only after commit, compensation runs on failure, sessions close on every path, and internal failures never expose traceback/path details to HTTP clients.
- The old gRPC server has no production execution or registration path. Only Task 3 scan/refinement source remains, as directed.
- The user-owned `.pytest-audit/`, `.pytest-tmp-e2e-gap/`, `.pytest-tmp-full-gap/`, and `backend/.pytest_tmp/` directories were neither staged nor removed.
- No subagent review was dispatched because the task explicitly prohibited subagents; the review above was performed directly.

## Concerns

- `grpc_server.py` still imports gRPC/protobuf solely for the temporary scan/refinement source and its retained tests. Task 3 must extract those operations and delete this final source file.
- The GitNexus CRITICAL label is aggregate migration size; its outlying scan/refinement flows were investigated as described above rather than ignored.
- The full suite's single SQLAlchemy warning predates this task. No test failure remains.

## Commit

- `04d9e78` — `feat: expose backend resources over local http`

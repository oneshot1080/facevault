### Task 2: Move supported synchronous behavior behind JSON resource routes

**Files:**
- Create: `backend/facevault/service/backend_api.py`
- Modify: `backend/facevault/service/http_server.py`
- Delete after equivalent tests pass: `backend/facevault/service/grpc_server.py`
- Rename/replace: `backend/tests/test_grpc_spec.py`, `backend/tests/test_grpc_persons.py`, `backend/tests/test_grpc_staging.py`
- Create: `backend/tests/test_http_resources.py`

**Interfaces:**
- `BackendApi` owns the current session, configuration, dashboard, staging, persons, event/undo, folder, composite-action, face-assignment, and GPU handler bodies. Its public methods receive primitive Python values and return JSON-safe dictionaries; it never imports `grpc`, protobuf, or a request/context object.
- `http_server` is only responsible for path matching, input decoding, error-to-status mapping, and invoking `BackendApi`.

- [ ] **Step 1: Run impact for every extraction target.** Run GitNexus upstream impact for `PhotoManagementServicer.GetConfig`, `UpdateConfig`, `GetDashboard`, `GetStagingItems`, `ResolveStagingItems`, `GetPersons`, `MergePersons`, `GetEventLog`, `Undo`, `GetFolders`, and `RunGpuBenchmark`. Summarize the blast radius; obtain explicit confirmation before any HIGH or CRITICAL target.

- [ ] **Step 2: Write resource-contract tests first.** Convert the existing gRPC behavior tests into HTTP integration tests using the Task 1 client fixture. Cover dashboard counters; config and folder validation; person CRUD, sample, merge and threshold changes; staging filters/paging/tags/resolution/replacement; event paging plus undo/batch undo; composite preview/apply; face assignment; and GPU response fields. Assert JSON property names and status/error objects, not Python implementation details.

- [ ] **Step 3: Run the converted tests and confirm red.** Run `pytest backend/tests/test_http_resources.py backend/tests/test_event_log_contract.py -q --basetemp D:\tmp\pytest-facevault-http-resources`. Expected: route and contract failures.

- [ ] **Step 4: Extract, do not rewrite, business logic.** Move the relevant bodies from `PhotoManagementServicer` into `BackendApi`, replacing protobuf message creation with the DTO dictionaries specified above and replacing `context.abort` with typed local exceptions (`ValidationError`, `NotFoundError`, `InternalApiError`) handled only by `http_server`. Preserve transactions, rollback/compensation, validation, event recording, `InferenceEngineCache`, and `StagingAllocationService` exactly. Compute list totals before applying page limits. Do not add a repository or service interface around this one concrete façade.

- [ ] **Step 5: Route the complete synchronous contract.** Implement each non-operation route in the contract table, validate route IDs/query values/JSON types at the boundary, and give `POST /backend/shutdown` the existing asynchronous, graceful shutdown behavior. Remove the now-dead gRPC handler copies only when every moved behavior is covered; do not leave a second executable server.

- [ ] **Step 6: Verify and commit.** Run `pytest backend/tests/test_http_resources.py backend/tests/test_event_log_contract.py backend/tests/test_staging_allocation_service.py -q --basetemp D:\tmp\pytest-facevault-http-resources`, then `git diff --check` and `detect_changes()`. Expected scope: HTTP adapter, extracted application behavior, converted transport tests. Commit `feat: expose backend resources over local http`.


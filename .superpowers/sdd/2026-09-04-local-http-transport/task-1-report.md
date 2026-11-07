# Task 1 report — authenticated local HTTP transport

## Implementation summary

- Added a standard-library `ThreadingHTTPServer` controller that binds only to `127.0.0.1:0`, exposes `host`, `port`, `shutdown()`, and `wait_closed()`, authenticates every request with `hmac.compare_digest`, emits compact JSON, and suppresses request logging.
- Added authenticated `GET /health`, bounded JSON parsing for POST bodies, standard JSON errors, and a daemon parent-PID watcher that follows the controller shutdown path.
- Replaced the default/gRPC CLI flow and Conda self-respawn with `run-http`; it requires a launch token and positive parent PID, initializes the DB, and writes only the readiness JSON record to stdout.
- Added hermetic HTTP fixture/tests with a plain test double instead of any real library.

## Files

- Added `backend/facevault/service/http_server.py`
- Added `backend/tests/test_http_transport.py`
- Updated `backend/facevault/main.py`
- Updated `backend/tests/conftest.py`

## Baseline and impact

- `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest tests/test_backend_instance.py tests/test_named_pipe_transport.py -q` from `backend`: `5 passed in 0.34s`.
- `USERPROFILE=<process temp> C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m facevault.main --help` from `backend`: passed; baseline exposed `run-grpc`.
- GitNexus upstream impact: `cli` LOW (2 direct callers, 0 processes); `run_grpc` LOW (0 direct callers, 0 processes); gRPC `serve` LOW (1 direct / 3 total callers, 0 processes). No HIGH/CRITICAL confirmation gate applied.

## RED evidence

1. Before implementation:

   ```text
   C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest tests/test_http_transport.py -q --basetemp D:\tmp\pytest-facevault-http-transport
   ERROR tests/test_http_transport.py
   ModuleNotFoundError: No module named 'facevault.service.http_server'
   1 error in 0.27s
   ```

2. Regression test before the JSON-object validation:

   ```text
   C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest tests/test_http_transport.py::test_json_null_is_rejected_with_a_standard_error -q --basetemp D:\tmp\pytest-facevault-http-transport-null
   FAILED ... RemoteDisconnected: Remote end closed connection without response
   1 failed in 0.30s
   ```

## GREEN and validation evidence

- Required focused run:

  ```text
  C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest tests/test_http_transport.py -q --basetemp D:\tmp\pytest-facevault-http-transport
  5 passed in 1.43s
  ```

  The run emitted one unrelated `PytestCacheWarning`: the sandbox cannot write the pre-existing `backend/.pytest_cache`. A cache-disabled repeat was clean:

  ```text
  ... pytest tests/test_http_transport.py -q --basetemp D:\tmp\pytest-facevault-http-transport-clean -p no:cacheprovider
  5 passed in 1.28s
  ```

- Focused regression suite:

  ```text
  ... pytest tests/test_backend_instance.py tests/test_named_pipe_transport.py tests/test_http_transport.py -q --basetemp D:\tmp\pytest-facevault-http-transport-all
  10 passed in 1.36s
  ```

- `USERPROFILE=<process temp> ... python -m facevault.main --help`: passed and now lists `run-http` (not `run-grpc`).
- `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m compileall -q facevault`: passed.
- `git diff --check`: passed (only Git's line-ending advisory appeared).

## Scope review and self-review

- GitNexus `detect_changes(repo="facevault")` reported the expected CLI/test bootstrap changes. It also marked existing `service` command flows as affected because the deleted default CLI body shifted source around that function; `context` confirmed the `service()` body and its `init_db`/`run_foreground` calls are unchanged. No unrelated behavior was edited.
- The handler has one response serializer, authenticates before route dispatch, never serializes/logs the token, rejects non-loopback/non-ephemeral construction, and bounds/parses JSON only for JSON POST bodies.
- Tests exercise the real loopback socket and CLI subprocess. A valid JSON `null` body is explicitly rejected with a standard error, avoiding a connection-close-without-response edge case.

## Concerns

- The required pytest base-temp directory is outside the workspace and needs elevated test execution in this environment. The test itself is hermetic; only pytest cache writes are blocked by the sandbox.
- Task 1 intentionally supplies `None`/a test double as `backend_api`; Task 2 owns the concrete API and route dispatch.

## Commit

- `b7e6d76` — `test: establish authenticated local http transport`

## Fix round 1/5 — scoped-review findings

### Files changed

- `backend/facevault/service/http_server.py`
- `backend/tests/test_http_transport.py`

### Fixes and coverage

- Moved authentication into `_HttpHandler.handle_one_request()` before dispatch, so every parsed method reaches the same `hmac.compare_digest` gate and unauthenticated unsupported methods return the standard 401 JSON rather than `BaseHTTPRequestHandler` HTML 501.
- Encoded both token values as UTF-8 bytes (with `surrogatepass`) before `hmac.compare_digest`; an arbitrary non-ASCII wrong header now remains an ordinary unauthorized request.
- Added `test_unsupported_method_and_non_ascii_token_return_standard_unauthorized`, which covers unauthenticated `PUT /health` and a non-ASCII wrong token.
- Strengthened `test_cli_readiness_port_serves_authenticated_health` to assert that stdout is empty after the one parsed readiness record.

### RED evidence

```text
C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest tests/test_http_transport.py::test_unsupported_method_and_non_ascii_token_return_standard_unauthorized -q --basetemp D:\tmp\pytest-facevault-http-transport-fix1-red -p no:cacheprovider
FAILED ... JSONDecodeError: Expecting value: line 1 column 1 (char 0)
1 failed in 0.30s
```

The unauthenticated `PUT` returned the old HTML 501 before the shared pre-dispatch guard.

### GREEN and validation evidence

```text
C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest tests/test_http_transport.py -q --basetemp D:\tmp\pytest-facevault-http-transport-fix1 -p no:cacheprovider
6 passed in 1.36s

C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m compileall -q facevault
passed

git diff --check
passed
```

GitNexus `detect_changes(repo="facevault")` before commit reports 2 changed files, 0 indexed changed symbols/processes, LOW risk. The new controller method is not yet indexed; its required upstream impact query returned no target rather than a HIGH/CRITICAL result.

### Commit

- `80f8101` — `fix: authenticate all local http methods`

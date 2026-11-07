### Task 1: Establish the authenticated loopback server and test harness

**Files:**
- Create: `backend/facevault/service/http_server.py`
- Create: `backend/tests/test_http_transport.py`
- Modify: `backend/facevault/main.py`
- Modify: `backend/tests/conftest.py`

**Interfaces:**
- `serve_http(backend_api, launch_token, parent_pid, host="127.0.0.1", port=0)` returns a server controller exposing its actual `port`, `shutdown()`, and `wait_closed()`.
- `run-http --launch-token <token> --parent-pid <pid>` initializes the DB, binds the server, then writes one stdout line `{"status":"ready","port":<integer>}`.
- `BackendApi` is accepted as a dependency but is not implemented until Task 2; the health route must work with a test double.

- [ ] **Step 1: Capture the baseline and impact.** Run `pytest backend/tests/test_backend_instance.py backend/tests/test_named_pipe_transport.py -q` and `python -m facevault.main --help` from `backend`. Run GitNexus upstream impact for `cli`, `run_grpc`, and `serve`; report the caller/process count and halt for user confirmation if any result is HIGH or CRITICAL.

- [ ] **Step 2: Write red transport tests.** Add hermetic pytest fixtures that start `serve_http` on `127.0.0.1:0` with a fixed test token and no real library. Assert the actual bound host is loopback, `/health` is `401` without a token and with a wrong token, accepts the correct header, rejects malformed JSON with the standard error object, and never reflects the token. Add CLI subprocess tests that parse the one readiness JSON line, prove the reported port accepts authenticated health, and prove an already-dead parent PID shuts the controller down.

- [ ] **Step 3: Run focused tests and confirm red.** Run `pytest backend/tests/test_http_transport.py -q --basetemp D:\tmp\pytest-facevault-http-transport`. Expected: import/route failures because the HTTP server does not exist.

- [ ] **Step 4: Implement the minimal server.** Use `ThreadingHTTPServer` and a single `BaseHTTPRequestHandler` subclass. Reject any non-loopback bind at construction, parse only `application/json` bodies with an explicit bounded content length, authenticate before dispatching, serialize all responses with one helper, and suppress default path-bearing request logs. Use `hmac.compare_digest` for the header. Run a daemon parent-watch thread using the platform's non-throwing process-existence check; it calls the controller's normal shutdown path when the supplied PID disappears. Do not import a web framework.

- [ ] **Step 5: Add the HTTP CLI without dual startup.** Replace the default and `run-grpc` Click flow with `run-http`, require nonempty launch token and positive parent PID, retain `BackendInstanceLock`, and make controlled shutdown stop the HTTP server and existing refinement scheduler. Remove the hard-coded Conda respawn from `cli`; the desktop launcher selects the interpreter explicitly in Task 5. Keep stdout reserved for readiness and write operational diagnostics through the existing file logger.

- [ ] **Step 6: Verify and commit.** Run the focused tests, `python -m compileall -q backend/facevault`, and `git diff --check`. Run `detect_changes()`; expected scope is CLI/server/test bootstrap only. Commit `test: establish authenticated local http transport`.


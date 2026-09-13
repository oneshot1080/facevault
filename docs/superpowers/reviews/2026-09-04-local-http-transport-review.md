# Local HTTP Transport Scoped Review

**Plan:** `docs/superpowers/plans/2026-09-04-local-http-transport.md`  
**Spec:** `docs/superpowers/specs/2026-09-04-local-http-transport-design.md`  
**Review Range:** `c0675ee..HEAD`  
**Status:** Approved / Clean  

---

## 1. Executive Summary

This migration replaces FaceVault's legacy desktop transport (gRPC, Google Protobuf, Windows Named Pipe proxy) with an authenticated, loopback-only JSON-over-HTTP transport (`127.0.0.1:<ephemeral-port>`).

All 7 tasks in the implementation plan have been executed:
- **Task 1:** Authenticated loopback HTTP server with timing-safe launch token verification and parent PID lifetime monitoring.
- **Task 2:** Transport-neutral `BackendApi` façade exposing synchronous resources (dashboard, folders, config, persons, staging, events, composite actions, GPU benchmarks) over JSON.
- **Task 3:** In-memory operation table and polling endpoints for asynchronous scan and refinement pipelines (`/operations/scan`, `/operations/refinement`, `/operations/{id}`, `/operations/{id}/cancel`).
- **Task 4:** WinUI C# client rewritten from generated protobuf / gRPC stubs to `HttpBackendClient` and `BackendContracts` records; pages updated to consume finite list pagination and operation polling.
- **Task 5:** App composition root owns a single `HttpClient` and `IBackendClient`; startup coordinator passes 32-byte cryptographically random token and parent PID via process environment; parses readiness JSON; graceful shutdown via `POST /backend/shutdown`.
- **Task 6:** Complete removal of `.proto`, generated Python `_pb2*.py` / C# `Photomgmt*.cs` files, `named_pipe_proxy.py`, obsolete NuGet packages (`Google.Protobuf`, `Grpc.Net.Client`, `Grpc.Tools`), and superseded plan updates. Source-level absence tests added.
- **Task 7:** End-to-end acceptance test (`backend/tests/test_http_acceptance.py`) passes in isolated temporary environment. Full verification suites pass with zero regressions.

---

## 2. Invariant & Boundary Verification

| Invariant | Implementation / Evidence | Verdict |
|---|---|---|
| **Loopback only** | `ThreadingHTTPServer` enforces `127.0.0.1` bind at construction. Rejects non-loopback binds. | PASS |
| **Ephemeral port** | Binds to port `0`, letting OS select port; emits readiness record `{"status":"ready","port":<int>}` to stdout. | PASS |
| **Token security** | 32-byte cryptographic token passed via `FACEVAULT_LAUNCH_TOKEN`, authenticated on every request via `hmac.compare_digest`. Never logged or persisted. Missing or wrong token returns 401. | PASS |
| **Parent lifetime** | Daemon thread monitors parent PID (`OpenProcess` on Windows / `os.kill(0)` on POSIX). Shuts down automatically when parent exits. | PASS |
| **Zero gRPC / Protobuf residue** | Static absence searches produce zero matches in production codebase. xUnit and pytest absence suites pass. | PASS |
| **Safe media operations** | All tests and acceptance run in hermetic temporary folders; real media library is never touched. | PASS |

---

## 3. Test & Verification Evidence

- **Backend Full Suite (`pytest backend/tests`):**
  - Result: 191 tests run — 190 passed, 1 skipped, 0 failed.
  - Duration: 51.63s.
- **Frontend Full Suite (`dotnet test frontend.tests`):**
  - Result: 104 tests run — 104 passed, 0 failed.
  - Duration: 305 ms.
- **Frontend Release Build (`dotnet build frontend -c Release -r win-x64`):**
  - Result: Succeeded with 0 Warnings, 0 Errors.
- **Absence Tests:**
  - `backend/tests/test_transport_absence.py`: 3 passed.
  - `frontend.tests/Services/TransportAbsenceContractTests.cs`: 5 passed.
- **E2E Acceptance Test:**
  - `backend/tests/test_http_acceptance.py`: 1 passed.
  - Validates full startup lifecycle, readiness parsing, health, folder patching, scan execution, polling, event logs, scan cancellation, and graceful shutdown.

---

## 4. Remaining Library Work

As noted in the plan ledger, Gate 1 (`docs/superpowers/plans/2026-08-13-library-completion.md`) was paused after Task 4 to complete this transport migration. The interrupted Task 4 scoped re-review and Tasks 5–9 can now be safely resumed on top of this clean HTTP transport foundation.

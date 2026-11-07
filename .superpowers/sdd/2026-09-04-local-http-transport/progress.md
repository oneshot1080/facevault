# SDD ledger — plan: docs/superpowers/plans/2026-09-04-local-http-transport.md

## Pre-flight review

| Tasks / text checked | Producer → consumer | Finding / ruling |
| --- | --- | --- |
| 1 ↔ 2 | Task 1 creates the authenticated server; Task 2 adds the synchronous route dispatch. | Sequential dependency; Task 1 exposes only `/health` through a test double. |
| 2 ↔ 3 | Task 2 creates `BackendApi`; Task 3 moves scan/refinement into it. | The Task 2 instruction to delete `grpc_server.py` once synchronous behavior is moved conflicts with Task 3 still needing its scan/refinement bodies. **Ruling:** Task 2 removes the executable gRPC server and extracts only its synchronous methods; it retains the file temporarily as a non-runnable source for Task 3. Task 3 extracts its final operation bodies and deletes the file. Cost if wrong: one temporary legacy file remains for one task, but no second live transport can run. |
| 2 ↔ 4 | Task 2 establishes the exact JSON contract; Task 4 serializes/deserializes it from WinUI. | Sequential dependency; DTO property names in the contract table are binding. |
| 3 ↔ 4 | Task 3 supplies operation snapshots; Task 4 polls them at 750 ms. | Sequential dependency; no streaming client remains after Task 4. |
| 4 ↔ 5 | Task 4 supplies `IBackendClient` / `HttpBackendClient`; Task 5 constructs exactly one client in `App`. | Sequential dependency; no page can construct a client. |
| 1 ↔ 5 | Task 1 CLI emits readiness; Task 5 parses it and passes token/PID. | Sequential dependency; readiness is one JSON stdout line only. |
| 6 ↔ 1–5 | Task 6 deletes every old transport artifact after coverage arrives. | Sequential dependency; it must preserve only historical docs with a supersession notice. |
| 7 ↔ 1–6 | Task 7 verifies the completed migration and records evidence. | Sequential dependency; it must also resume the separate Task 4 library re-review. |
| Task 1 internal consistency | Test double `BackendApi` is accepted before the production façade exists. | Consistent: `/health` is transport-owned and needs no business method. |
| Task 5 launch command | Plan rejects the machine-specific Conda path but does not name a deployment command. | **Ruling:** development launch uses `python -m facevault.main run-http` from the configured app working directory; release packaging may replace the process command only when it supplies a bundled backend executable. Cost if wrong: a machine without `python` on PATH needs release packaging before desktop launch. |
| Task 2 removal timing | Global constraint forbids a completed gRPC runtime, while Task 2/3 divide extraction. | Consistent with the Task 2 ruling: no gRPC endpoint is registered after Task 2; final source deletion occurs in Task 3 and is verified in Task 6. |

## Baseline

- Workspace verified: normal checkout on `master`; user explicitly authorized direct work on this branch.
- Workspace: `.superpowers/sdd/2026-09-04-local-http-transport/` (ignored, plan-specific).
- `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest tests/test_backend_instance.py tests/test_named_pipe_transport.py -q` from `backend`: **5 passed in 0.29s**.
- `python -m facevault.main --help` with `USERPROFILE` directed to the process temp directory: **passed**; it exposes the current `run-grpc` and Windows-service commands as expected before Task 1.
- Initial `python` PATH lookup and root-relative test invocation failed before tests started; the project interpreter and `backend` test working directory above are the valid baseline command.
- GitNexus impact: `cli` LOW (2 direct, 0 processes); `run_grpc` LOW (0 direct); `serve` LOW (1 direct, 3 total, 0 processes). No confirmation gate required.

## Task execution

- Task 1: fix round 1/5 (4 addressed, 0 open — common method authentication, Unicode-safe token comparison, boundary tests, single readiness stdout; commits `b7e6d76..80f8101`).
- Task 1: complete (commits `3190994..80f8101`, review clean).
- Task 2: complete (commits 80f8101..HEAD, review clean).
- Task 3 GitNexus impacts: IngestPhotos, GetScanProgress, StopScan, TriggerRefinement, GetOperationProgress were LOW (pre-verified). BackendApi and HttpServerController LOW (1 direct caller, 0 affected processes).
- Task 3: complete (commits 04d9e78..f98b019, review clean).
- Task 4: complete (commits f98b019..f2c509f, review clean).
- Task 5: complete (HTTP backend startup, readiness parsing, single HttpClient/BackendClient ownership, graceful shutdown, all 99 tests passing).
- Task 6: complete (gRPC/protobuf/Named Pipe artifacts removed, package references removed, test links cleaned, absence tests green, superseded plan headers recorded).
- Task 7: complete (acceptance test passed, full suites green: backend 190 passed, frontend 104 passed, release build 0 warnings/errors, review document written).
- Plan status: COMPLETE. All 7 tasks verified and closed.



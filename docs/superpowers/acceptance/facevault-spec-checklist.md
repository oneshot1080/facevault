# FaceVault specification acceptance evidence

This checklist records evidence from the current implementation worktree.

## Verified

- Versioned schema migration preserves legacy rows and emits `schema_migration`.
- Event log validates event types, actors, and non-empty trigger reasons.
- Person/config undo restores `before_state`; batch undo is exposed by gRPC.
- Detection confidence/quality/overlap gates are covered by backend tests.
- Refinement candidate sets are bounded and model-version-isolated through `VectorIndex`.
- `VectorIndex` uses sqlite-vec cosine search when available and falls back to SQL/Numpy when it is not.
- Bulk cold-start clustering is isolated by `import_batch_id` and remains inactive until onboarding.
- Body hints remain staging-only; same-day co-occurrence records bounded counts/confidence.
- gRPC contract includes refinement, assignment, operation progress, composite preview/apply, and batch undo.
- Frontend uses Named Pipe endpoint by default, with a Windows byte-stream proxy to loopback gRPC.
- Heartbeat, retries, circuit breaker, restart limit, graceful shutdown, and application error logging are implemented.
- Frontend user mutations are MediatR requests with dedicated handlers behind `UserActionCommandBus`; command dispatch is covered by frontend tests.
- Staging mutations require confirmation; history renders before/after snapshots; settings expose spec controls.

## Verification results

- Backend: `56 passed, 1 deselected` with the configured local Python environment, including the end-to-end service flow and Shutdown RPC.
- Named Pipe transport: runtime pywin32 client/proxy/loopback smoke test passes; duplex deadlock is covered.
- Frontend unit tests: `4 passed` on `net8.0`, including MediatR-backed command dispatch.
- Backend lifecycle smoke: gRPC Shutdown request schedules graceful stop and the server termination event is observed after the grace handoff.
- Production model smoke: local `buffalo_l` CPU + packaged `yolov8n.pt` ingested one image as `1 photo / 1 face / 1 embedding / 1 body` with `photo_ingested` audit event.
- Opt-in production E2E: `test_production_models_ingest_refine_merge_undo` passes with local `buffalo_l` + YOLO weights.
- Packaged WinUI smoke: the Release executable starts with a native window (`FaceVault Offline Manager`), UI Automation finds navigation controls, and selecting `Staging Area` exposes `Staging Area Review`/`StagingListView`.
- Packaged lifecycle smoke: closing the native window exits the frontend within 15 seconds; killing its gRPC backend child is followed by a new backend PID after the 8-second heartbeat window.
- Frontend Release build: exit code 0; existing nullable/generated-source warnings remain.
- GitNexus `detect_changes()` was run before each implementation commit.

## Still requiring runtime evidence

- Composite merge requests now carry `batch_id`; backend per-item event and batch undo are covered, but packaged UI multi-item runtime evidence remains.

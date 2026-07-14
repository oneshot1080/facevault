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
- Heartbeat, retries, circuit breaker, restart limit, graceful shutdown, and application error logging are implemented. The backend owns `Local\\FaceVault.Backend`; frontend startup first pings the shared Named Pipe and serializes spawn/readiness attempts.
- Frontend user mutations are MediatR requests with dedicated handlers behind `UserActionCommandBus`; command dispatch is covered by frontend tests.
- Person merge UI requests a typed composite preview, shows the exact JSON item list, requires explicit confirmation, and applies through a batch-id-bearing MediatR command.
- Person selection records checkbox state directly in its view model, so `Merge Selected` enables only after exactly two persons are selected.
- Staging mutations require confirmation; history renders before/after snapshots; settings expose spec controls.

## Verification results

- Backend: `60 passed, 1 deselected` with the configured local Python environment, including the end-to-end service flow, exact composite preview, Shutdown RPC, and concurrent Named Pipe transport.
- Named Pipe transport: runtime pywin32 client/proxy/loopback smoke test passes; duplex deadlock and two concurrent clients are covered.
- Frontend unit tests: `10 passed` on `net8.0`, including MediatR-backed command dispatch, composite preview/apply dispatch, restart policy, startup serialization, and five-second shutdown grace.
- Backend lifecycle smoke: gRPC Shutdown request schedules graceful stop and the server termination event is observed after the grace handoff.
- Production model smoke: local `buffalo_l` CPU + packaged `yolov8n.pt` ingested one image as `1 photo / 1 face / 1 embedding / 1 body` with `photo_ingested` audit event.
- Opt-in production E2E: `test_production_models_ingest_refine_merge_undo` passes with local `buffalo_l` + YOLO weights.
- Packaged WinUI smoke: the Release executable starts with a native window (`FaceVault Offline Manager`), UI Automation finds navigation controls, and selecting `Staging Area` exposes `Staging Area Review`/`StagingListView`.
- Packaged lifecycle smoke: closing the native window exits the frontend within 15 seconds; killing its gRPC backend child is followed by a new backend PID after the 8-second heartbeat window.
- Packaged lifecycle regression: `AppWindow.Closing` now cancels the first close, waits for the backend Shutdown/grace period, then closes the window; the verified close leaves neither the frontend nor its backend child process orphaned.
- Single-instance runtime smoke: a ready backend kept serving while a second `run-grpc` invocation exited successfully without binding a competing port.
- Composite UI contract: `PersonsPage.MergeButton_Click` now follows preview → confirmation → apply, while the backend preview enumerates the source person and every moved subcluster with before/after states.
- Packaged composite E2E: seeded two temporary Persons, selected both through native UI input, displayed the exact Person/subcluster preview, applied the merge, and confirmed two per-item events sharing one batch ID. Batch undo restored both persons/subclusters and created two revert events.
- Frontend Release build: exit code 0; existing nullable/generated-source warnings remain.
- GitNexus `detect_changes()` was run before each implementation commit.

## Remaining release hygiene

- Build-generated protobuf source and build/cache artifacts remain dirty by design; they are excluded from source commits.

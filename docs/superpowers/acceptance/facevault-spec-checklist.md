# FaceVault specification acceptance evidence

This checklist records evidence from the current implementation worktree.

## Verified

- Versioned schema migration preserves legacy rows and emits `schema_migration`.
- Event log validates event types, actors, and non-empty trigger reasons.
- Person/config undo restores `before_state`; batch undo is exposed by gRPC.
- Detection confidence/quality/overlap gates are covered by backend tests.
- Refinement candidate sets are bounded and model-version-isolated through `VectorIndex`.
- Bulk cold-start clustering is isolated by `import_batch_id` and remains inactive until onboarding.
- Body hints remain staging-only.
- gRPC contract includes refinement, assignment, operation progress, composite preview/apply, and batch undo.
- Frontend uses Named Pipe endpoint by default, with a Windows byte-stream proxy to loopback gRPC.
- Heartbeat, retries, circuit breaker, restart limit, graceful shutdown, and application error logging are implemented.
- Staging mutations require confirmation; history renders before/after snapshots; settings expose spec controls.

## Verification results

- Backend: `47 passed` with the configured local Python environment, including the end-to-end service flow.
- Frontend Release build: exit code 0; existing nullable/generated-source warnings remain.
- GitNexus `detect_changes()` was run before each implementation commit.

## Still requiring runtime evidence

- A real Windows Named Pipe client/server smoke test with the packaged desktop app.
- Full WinUI UI automation suite and end-to-end ingest/refine/merge/undo test using production models.
- Composite merge requests now carry `batch_id`; remaining runtime evidence is per-item verification for multi-item composite actions.

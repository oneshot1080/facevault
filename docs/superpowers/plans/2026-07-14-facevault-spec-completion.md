# FaceVault Specification Completion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `Superpowers:subagent-driven-development` (recommended) or `Superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Hoàn thiện FaceVault để đáp ứng các hành vi, API, data invariant và desktop lifecycle trong `system_specification_final (2).md`.

**Architecture:** Giữ Clean Architecture/Unit of Work hiện có, nhưng tách các use case ingestion, assignment, refinement, contextual hints, migration và undo thành service có interface rõ ràng. Backend Python tiếp tục sở hữu SQLite/ML; frontend chỉ truy cập qua gRPC Named Pipe.

**Tech Stack:** Python 3.11, SQLite WAL, SQLAlchemy, InsightFace SCRFD/ArcFace ONNX, YOLOv8, sqlite-vec qua `VectorIndex`, gRPC Named Pipe, .NET 8 WinUI 3, CommunityToolkit.Mvvm.

## Global Constraints

- Mọi thay đổi symbol phải có GitNexus `impact({target, direction: "upstream"})` trước khi sửa; HIGH/CRITICAL phải được báo cáo và xử lý trước.
- Mọi mutation đi qua Unit of Work và tạo `event_log` before/after; không có mutation im lặng.
- `DEFAULT_THRESHOLD=0.32`, `HARD_CEILING=0.42`, `DEFAULT_THRESHOLD_FLOOR=0.20`, `MIN_N_FOR_DYNAMIC=5`, `k=1.5`, `REVIEW_MARGIN=0.08`.
- `MAX_EXEMPLARS=8`, ANN `top_k=20`, `REFINE_TRIGGER_COUNT=200`, `REFINE_INTERVAL=24h`, `REFINE_MAX_CANDIDATES=5000`.
- Person merge không bao giờ tự động; body hint không bao giờ tự động gán Person.
- Refinement thường chỉ chạy trên candidate set bị chặn; bulk cold-start là ngoại lệ duy nhất.
- Production IPC dùng `\\.\pipe\FaceVault`; TCP loopback chỉ là transport test adapter.
- Migration phải giữ dữ liệu hiện tại, backup trước khi chạy và không reset DB tự động.
- Không sửa hoặc hoàn tác artefact build/cache đang dirty trong working tree.

---

### Task 1: Baseline, migration framework và schema invariants

**Files:**
- Create: `backend/facevault/db/migrations/0001_spec_completion.py`
- Modify: `backend/facevault/db/database.py`
- Modify: `backend/facevault/db/models.py`
- Test: `backend/tests/test_schema_migration.py`

**Interfaces:**
- Produces `CURRENT_SCHEMA_VERSION: int`, `apply_migrations(engine) -> None`, and `backup_database(path: Path) -> Path`.
- Adds `BackgroundJob`, `ModelMigrationJob` metadata and indexes for `event_log`, `staging_items`, `faces.model_version_id`.

- [ ] **Step 1: Write failing migration tests**

```python
def test_migration_preserves_existing_rows(tmp_path):
    db = tmp_path / "facevault.sqlite"
    create_legacy_fixture(db)
    apply_migrations(make_engine(db))
    with make_session(db)() as session:
        assert session.query(Photo).count() == 1
        assert session.query(EventLog).filter_by(event_type="schema_migration").count() == 1
```

- [ ] **Step 2: Run `python -m pytest tests/test_schema_migration.py -v` and confirm failure because versioned migration is absent.**
- [ ] **Step 3: Implement version table, backup, WAL configuration, idempotent migration and `schema_migration` event.**
- [ ] **Step 4: Add constraints/indexes without deleting existing rows; preserve legacy migration behavior.**
- [ ] **Step 5: Run the test and then `python -m pytest tests/test_migration.py tests/test_schema_migration.py -v`; expected: PASS.**
- [ ] **Step 6: Commit `feat: add versioned schema migrations and job metadata`.**

### Task 2: Event log, Unit of Work và undo contract

**Files:**
- Modify: `backend/facevault/core/event_log_repo.py`
- Modify: `backend/facevault/core/uow.py`
- Modify: `backend/facevault/service/grpc_server.py`
- Test: `backend/tests/test_event_log_contract.py`, `backend/tests/test_undo.py`

**Interfaces:**
- `EventLogRepository.add_log(event_type, actor, target_type, target_id, trigger_reason, before_state=None, after_state=None, batch_id=None)` rejects missing `trigger_reason` and serializes deterministic JSON.
- `UndoService.undo_event(event_id) -> UndoResult` and `UndoService.undo_batch(batch_id) -> UndoResult` apply `before_state` in the same transaction.
- `MutationContext(request_id, actor, batch_id)` is passed by all mutation services.

- [ ] **Step 1: Add failing tests for required before/after, event type validation, item undo, batch undo and config undo.**
- [ ] **Step 2: Run targeted tests and verify failure on current incomplete event coverage.**
- [ ] **Step 3: Implement a single event type registry containing every type from specification section 8.2.**
- [ ] **Step 4: Refactor rename, threshold update, merge, delete, staging resolution, config update and reset/migration paths to log through `EventLogRepository`.**
- [ ] **Step 5: Implement exact Person/Subcluster/Config rollback from `before_state`; create `person_merge_reverted` only after successful rollback.**
- [ ] **Step 6: Run `python -m pytest tests/test_event_log_contract.py tests/test_undo.py -v`; expected: PASS.**
- [ ] **Step 7: Commit `feat: enforce auditable mutations and reversible actions`.**

### Task 3: Detection pipeline và online assignment

**Files:**
- Modify: `backend/facevault/core/ingestion_service.py`
- Modify: `backend/facevault/core/assignment.py`
- Create: `backend/facevault/infrastructure/vector_index.py`
- Test: `backend/tests/test_ingestion_spec.py`, `backend/tests/test_assignment_spec.py`

**Interfaces:**
- `VectorIndex.search(vector: np.ndarray, top_k: int, model_version_id: int) -> list[VectorCandidate]`.
- `IngestionService.ingest_file(path: str, batch_id: str | None = None) -> Photo | None`.
- `assign_face_to_subclusters(...) -> AssignmentResult` with outcomes `auto`, `review`, `new_subcluster`.

- [ ] **Step 1: Add failing tests for confidence `<0.5`, quality `<0.3`, IoU overlap `>0.6`, dedup by hash, and corrupt-file event.**
- [ ] **Step 2: Add failing boundary tests for threshold `0.32`, ceiling `0.42`, review margin `0.08`, and exemplar cap `8`.**
- [ ] **Step 3: Run targeted tests and confirm current unmatched-face behavior fails the new-subcluster test.**
- [ ] **Step 4: Implement confidence filtering before quality/embedding and overlap suppression with `face_discarded_overlap`.**
- [ ] **Step 5: Implement sqlite-vec behind `VectorIndex`; filter ANN candidates by model version and keep centroid out of final acceptance decisions.**
- [ ] **Step 6: Implement new subcluster creation with one exemplar, member row, `new_subcluster_created`, and complete trigger metrics.**
- [ ] **Step 7: Update exemplar replacement to persist the actual selected face IDs and recompute intra mean/std.**
- [ ] **Step 8: Run `python -m pytest tests/test_ingestion_spec.py tests/test_assignment_spec.py tests/test_exemplars.py tests/test_quality.py -v`; expected: PASS.**
- [ ] **Step 9: Commit `feat: complete spec-compliant ingestion and online assignment`.**

### Task 4: Bounded refinement và job execution

**Files:**
- Modify: `backend/facevault/core/refinement_candidates.py`
- Modify: `backend/facevault/core/refinement_runner.py`
- Create: `backend/facevault/core/refinement_service.py`
- Test: `backend/tests/test_refinement_spec.py`

**Interfaces:**
- `build_candidate_set(session, since: datetime | None, k_neighbors=20, max_batch=5000) -> CandidateSet`.
- `RefinementService.start(request: RefineRequest) -> str` returns a `job_id`.
- `RefinementService.stream_progress(job_id) -> Iterator[OperationProgress]`.

- [ ] **Step 1: Add failing tests for staging + new faces + ANN neighbors + p90 high-variance members and hard cap 5000.**
- [ ] **Step 2: Add failing tests proving refinement never queries all faces for a normal run.**
- [ ] **Step 3: Add failing tests for `suggested_split`, same-Person merge, cross-Person staging and no automatic Person merge.**
- [ ] **Step 4: Implement candidate-set provenance and persist the last refinement timestamp.**
- [ ] **Step 5: Run HDBSCAN in `ProcessPoolExecutor(max_workers=2)` with DBSCAN fallback only when HDBSCAN is unavailable.**
- [ ] **Step 6: Persist `background_jobs` status `pending/running/completed/failed`, progress, error and request ID.**
- [ ] **Step 7: Add scheduler triggers for 200 unresolved items, 24-hour interval and manual invocation.**
- [ ] **Step 8: Run `python -m pytest tests/test_refinement_spec.py tests/test_refinement_candidates.py tests/test_refinement_runner.py tests/test_refinement_suggester.py -v`; expected: PASS.**
- [ ] **Step 9: Commit `feat: add bounded refinement jobs and suggestions`.**

### Task 5: Body context, cold-start và model migration

**Files:**
- Create: `backend/facevault/core/body_context.py`
- Create: `backend/facevault/core/bulk_import_service.py`
- Create: `backend/facevault/core/model_migration_service.py`
- Test: `backend/tests/test_body_context.py`, `backend/tests/test_bulk_import.py`, `backend/tests/test_model_migration.py`

**Interfaces:**
- `BodyContextService.create_hints(photo_id: int) -> list[StagingItem]`.
- `BulkImportService.run(paths, import_batch_id) -> str`.
- `ModelMigrationService.start(model_version_id) -> str`.

- [ ] **Step 1: Add failing tests for burst `<5s`, same-day co-occurrence, repeated hints, and body-only images.**
- [ ] **Step 2: Add failing tests for bulk import isolation and onboarding-required inactive subclusters.**
- [ ] **Step 3: Add failing tests proving old/new embeddings never enter the same ANN search.**
- [ ] **Step 4: Implement body hint scoring as staging-only contextual evidence; create `body_hint_created`, accepted and rejected events.**
- [ ] **Step 5: Implement batch detect/embed without sequential assignment, HDBSCAN per batch/shard, max-8 exemplars and `bulk_import_clustered`.**
- [ ] **Step 6: Implement model activation/deprecation, re-embed queue, progress streaming and version-isolated assignment.**
- [ ] **Step 7: Run the three targeted test files; expected: PASS.**
- [ ] **Step 8: Commit `feat: add body context bulk import and model migration`.**

### Task 6: gRPC contract, Named Pipe and reliability

**Files:**
- Modify: `backend/facevault/service/photomgmt.proto`
- Modify: `backend/facevault/service/grpc_server.py`
- Modify: `frontend/Services/GrpcService.cs`
- Test: `backend/tests/test_grpc_spec.py`, `frontend.tests/Services/GrpcServiceTests.cs`

**Interfaces:**
- Add RPCs: `AssignFaces`, `TriggerRefinement`, `GetOperationProgress`, `PreviewCompositeAction`, `ApplyCompositeAction`, `UndoBatch`.
- Production server address: `npipe:////./pipe/FaceVault`.
- Test adapter address: ephemeral loopback TCP only.

- [ ] **Step 1: Add proto contract tests for all RPC names, request fields, streaming responses and error status mapping.**
- [ ] **Step 2: Regenerate Python and C# gRPC bindings with the repository regeneration command.**
- [ ] **Step 3: Implement Named Pipe endpoint and keep an injectable test transport.**
- [ ] **Step 4: Add request ID metadata, three retries for IPC calls, circuit breaker after five consecutive failures for 60 seconds, and bounded heavy-query timeouts.**
- [ ] **Step 5: Add heartbeat every 8 seconds, graceful shutdown after active jobs finish or 60 seconds, and frontend restart up to two times.**
- [ ] **Step 6: Run backend gRPC integration tests and frontend service tests; expected: PASS.**
- [ ] **Step 7: Commit `feat: complete typed gRPC contract and Named Pipe lifecycle`.**

### Task 7: Staging, dashboard, history and settings UI

**Files:**
- Modify: `frontend/Views/StagingPage.xaml.cs`
- Modify: `frontend/Views/HistoryPage.xaml.cs`
- Modify: `frontend/Views/SettingsPage.xaml.cs`
- Test: `frontend.tests/Views/StagingPageTests.cs`, `frontend.tests/Services/GrpcServiceTests.cs`

**Interfaces:**
- Staging view consumes `IGrpcService.GetStagingItemsAsync` and exposes accept/reject/assign/create/preview commands.
- History view displays `EventLogEntry.BeforeState` → `AfterState` and supports item/batch undo.
- Settings writes all four configurable parameters through `UpdateConfig` and receives a `config_changed` event.

- [ ] **Step 1: Add UI tests for loading/filtering staging and rendering raw decision metrics.**
- [ ] **Step 2: Implement Staging page commands and preview dialog; no action mutates data before confirmation.**
- [ ] **Step 3: Add dashboard date/event/actor filters and recent-change grouping.**
- [ ] **Step 4: Add face/photo and Person/subcluster history projections from event log.**
- [ ] **Step 5: Wire settings sliders for `k`, review margin, refine trigger count and Person merge threshold; persist before/after.**
- [ ] **Step 6: Run `dotnet test frontend.tests/FaceVault.Tests.csproj`; expected: PASS.**
- [ ] **Step 7: Commit `feat: complete staging transparency and settings UI`.**

### Task 8: Error handling, documentation and full acceptance

**Files:**
- Modify: `backend/facevault/main.py`
- Modify: `frontend/App.xaml.cs`
- Create: `docs/superpowers/acceptance/facevault-spec-checklist.md`
- Test: `backend/tests/test_end_to_end_spec.py`

- [ ] **Step 1: Add failing end-to-end tests for ingest → assignment → staging → refinement → merge → undo.**
- [ ] **Step 2: Implement backend uncaught-exception logging to `critical_errors.log` and gRPC `StatusCode.Internal`.**
- [ ] **Step 3: Implement frontend unhandled-exception dialog and controlled backend restart.**
- [ ] **Step 4: Run backend tests with `python -m pytest backend/tests -q`; expected: PASS.**
- [ ] **Step 5: Run frontend tests with `dotnet test frontend.tests/FaceVault.Tests.csproj`; expected: PASS.**
- [ ] **Step 6: Build with `dotnet build frontend/FaceVault.csproj -c Release -r win-x64 -p:Platform=x64`; expected: exit code 0.**
- [ ] **Step 7: Review every section 1–15 of `system_specification_final (2).md` against the acceptance checklist and record evidence paths.**
- [ ] **Step 8: Run GitNexus `detect_changes()`; verify only intended symbols and flows are affected.**
- [ ] **Step 9: Commit `chore: verify specification completion and release readiness`.**

## Quality Gates

- No phase proceeds while its targeted tests fail.
- No mutation is merged without a preceding GitNexus impact report.
- No commit is created without `detect_changes()` review.
- No production release proceeds until Named Pipe integration, migration preservation, full event auditability and end-to-end undo pass.

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-07-14-facevault-spec-completion.md`.

Recommended execution: use `Superpowers:subagent-driven-development`, one fresh worker per task with review after every task. Inline execution is also possible with `Superpowers:executing-plans` and the quality gates above.

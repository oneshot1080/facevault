# SDD ledger — plan: docs/superpowers/plans/2026-08-13-library-completion.md

- Execution consent: user explicitly approved working in place on `master` on 2026-08-24 because the existing Task-1 changes are staged here.
- Plan base: `1a58d1651a65c2f64a0d3be0f59055cd838809ff`.
- Existing flat ledger `.superpowers/sdd/progress.md` belongs to `docs/superpowers/plans/2026-07-15-ingest-watcher-integrity.md`; left untouched.
- Baseline evidence carried from review: backend 140 passed, 1 skipped, 7 failed; frontend 68 passed; frontend tests/build succeed with duplicate protobuf warnings. The seven backend failures expose the legacy `Person_<id>` destination contract.

## Preflight conflict scan

| Scope | Producer / consumer relationship | Finding / ruling |
| --- | --- | --- |
| Task 1 self | Tests require isolated `output_dir`; files list names `config.py`, while Step 4 forbids environment-dependent production defaults. | Ruling: keep isolation in test fixtures and change `config.py` only if a focused failing behavior test proves it necessary — avoids production test leakage; cost if wrong: an untested production config edge remains for a later focused task. |
| Task 2 self | Model test creates `PhotoLocation.person_id` values and schema migration must preserve existing photos. | Consistent; tests must create valid people when SQLite foreign keys are enabled. |
| Task 3 self | Backfill must inspect active managed directories yet never enumerate `DoNot_Scan`. | Consistent; bounded immediate-child iteration, not recursive traversal. |
| Task 4 self | Allocator owns policy; organizer only executes explicit locations; obsolete copies disappear only after commit. | Consistent if journal preparation precedes filesystem mutation and completion follows DB commit. |
| Task 5 self | `IngestPhotos` allocates exactly once after recognition and excludes all managed outputs during Normal Scan. | Consistent; preserve progress/cancel semantics. |
| Task 6 self | Force Rescan enters selected managed folders but preserves manual authority and processes each hash once. | Consistent; `DoNot_Scan` rejection occurs before hash/stat/open. |
| Task 7 self | Rename updates filesystem, `PhotoLocation`, canonical projection, and audit atomically. | Consistent; case-only rename needs one journaled intermediate step. |
| Task 8 self | Additive protobuf counters and frontend presentation, generated files regenerated rather than hand-edited. | Consistent; generated-source ownership warnings are resolved by the later reproducible-release plan. |
| Task 9 self | Example uses a high-level `app` fixture that may not exist; requirement is real deterministic behavior, not that exact test harness. | Ruling: use the smallest real existing integration boundary and helpers; do not build a fake application facade just to mirror pseudocode — cost if wrong: acceptance test shape differs from the sketch while preserving all observable assertions. |
| Tasks 1 ↔ 2 | Task 1 isolates every DB test; Task 2 adds schema/model tests using that fixture. | Compatible. |
| Tasks 1 ↔ 3 | Task 3 consumes `is_forbidden_path` and managed-directory policy. | Compatible; Task 3 must not weaken normalization or boundary checks. |
| Tasks 1 ↔ 4 | Task 4 consumes name validation and replaces legacy `Person_<id>` policy, but the remediation spec requires the seven current integration failures green at the first gate before Task 2. | Ruling: Task 1 includes the minimum shared-source display-name fix and covering regression test needed to restore the current suite; Task 4 later replaces that transitional path choice with explicit allocation. Cost if wrong: one small organizer hunk is touched earlier than the library plan's file list. |
| Tasks 1 ↔ 5 | Task 5 consumes `managed_scan_exclusions`; Task 1 defines it. | Compatible. |
| Tasks 1 ↔ 6 | Task 6 consumes the absolute forbidden-path guard for Force Rescan. | Compatible; explicit paths are rejected before filesystem access. |
| Tasks 1 ↔ 7 | Both touch `library_paths.py`; Task 7 adds rename orchestration using Task-1 validation. | Compatible; preserve Task-1 public functions. |
| Tasks 1 ↔ 9 | Task 9 proves test isolation and `DoNot_Scan` behavior end to end. | Compatible. |
| Tasks 2 ↔ 3 | Task 3 consumes `PhotoLocation` and schema v3. | Compatible; Task 2 performs schema only, Task 3 owns filesystem backfill. |
| Tasks 2 ↔ 4 | Task 4 persists/reconciles `PhotoLocation`. | Compatible; retain `Photo.file_path` as canonical projection. |
| Tasks 2 ↔ 6 | Both touch models/migration; Task 6 adds assignment authority after Task 2 creates v3. | Ruling: because v3 is not released before this branch completes, fold `authority` into the pending v3 migration unless evidence shows a persisted v3 database must be upgraded; cost if wrong: a developer database created mid-branch may need rebuild instead of an extra migration. |
| Tasks 2 ↔ 7 | Rename updates `PhotoLocation.path` created by Task 2. | Compatible. |
| Tasks 2 ↔ 9 | Acceptance counts one logical photo across multiple locations. | Compatible. |
| Tasks 3 ↔ 4 | Backfill supplies current locations; allocator reconciles desired locations. | Compatible; allocator must be idempotent over backfilled rows. |
| Tasks 3 ↔ 6 | Backfill establishes logical media before Force Rescan coalesces hashes. | Compatible. |
| Tasks 3 ↔ 9 | Acceptance includes migration safety and same-hash coalescing. | Compatible. |
| Tasks 4 ↔ 5 | Task 5 consumes `allocate_photo` and removes duplicate organizers. | Compatible; exactly one allocation call per committed ingestion. |
| Tasks 4 ↔ 6 | Force Rescan uses the same desired-location reconciler. | Compatible; no rescan-specific path policy. |
| Tasks 4 ↔ 7 | Both touch the filesystem journal and `test_staging_allocation_service.py`. | Compatible; Task 7 extends journal operation type without changing allocation contracts. |
| Tasks 4 ↔ 8 | Task 8 derives placement counters from `AllocationResult`. | Compatible; counters reflect completed placement only. |
| Tasks 4 ↔ 9 | Acceptance verifies display-name folders and full additional-person copies. | Compatible. |
| Tasks 5 ↔ 6 | Both touch ingestion, `grpc_server.py`, and ingestion/gRPC tests. | Compatible in order: Task 6 extends Task-5 single-allocation flow with rescan semantics. |
| Tasks 5 ↔ 8 | Both touch `grpc_server.py`; Task 8 adds transport counters to Task-5 results. | Compatible; do not alter scan throttle/cancellation. |
| Tasks 5 ↔ 9 | Acceptance runs Normal Scan through the Task-5 route. | Compatible. |
| Tasks 6 ↔ 7 | Both touch `grpc_server.py`; rescan settles locations before rename moves a directory. | Compatible; RPC handlers keep separate transaction scopes. |
| Tasks 6 ↔ 8 | Both touch `grpc_server.py`; Task 8 reports Task-6 placement results. | Compatible. |
| Tasks 6 ↔ 9 | Acceptance verifies manual decisions survive Force Rescan. | Compatible. |
| Tasks 7 ↔ 8 | Both touch person RPC/UI flow through `grpc_server.py`; Task 8 exposes backend rename errors. | Compatible; Task 8 must not duplicate validation in UI. |
| Tasks 7 ↔ 9 | Acceptance verifies physical folder rename and collision rejection. | Compatible. |
| Tasks 8 ↔ 9 | Acceptance consumes truthful placement/rename transport. | Compatible. |

## Task progress

- Task 1 BASE: `1a58d1651a65c2f64a0d3be0f59055cd838809ff`.
- Task 1 impact: `validate_folder_sets` LOW (2 direct callers, 1 affected UpdateFolders flow); `Config` MEDIUM (10 direct importers, 0 affected processes); `FileOrganizer._person_directory` LOW (3 direct callers, 1 organizer flow); test `session` fixture LOW (0 callers/processes). No HIGH/CRITICAL result.
- Task 1: fix round 1/5 (3 addressed, 0 open — organizer validates persisted names; forbidden-path policy handles symlink/junction aliases; exact fixture/config impact recorded; commits `f47afa7..415bc4c`).
- Task 1: complete (commits `1a58d16..415bc4c`, review clean).
- Task 2 BASE: `415bc4cdc25b4ab4df234ec110f2ceacabd923eb`.
- Task 2 impact warning: `Photo` CRITICAL lower-bound (52 direct, 64 total; broad model imports); `init_db` CRITICAL exact (14 direct, 59 total, 28 startup/RPC flows); `apply_migrations` LOW (0 callers/processes). Ruling: Task 2 adds a sibling `PhotoLocation` model and idempotent schema v3 only; it does not edit `Photo` or `init_db`. Any drift outside database model/migration/tests is load-bearing and must stop review. Cost if wrong: hidden dynamic model consumers may expose migration compatibility failures, covered by the full backend suite and idempotency tests.
- Task 2: minor (deferred): required indexes are implemented but duplicate-path, duplicate `(photo_id, person_id)`, and photo-lookup index behavior are not directly regression-tested; final review must triage.
- Task 2: complete (commits `415bc4c..de730a3`, review clean with 1 deferred minor).
- Task 3 BASE: `de730a3a58c7e2f049c706d61db0664f5f85c9bb`.
- Task 3 impact warning: `init_db` CRITICAL exact (14 direct, 59 total, 28 startup/RPC flows across Service/Tests/Facevault/Engine); `Photo.file_path` LOW exact (0 callers/processes in the current graph). Ruling: integrate exactly one idempotent backfill call after schema migration and before staging normalization; preserve startup behavior otherwise. Cost if wrong: all DB-backed RPC startup paths may fail, so startup/idempotency/full-suite tests are mandatory.
- Task 3 discovery: existing `normalize_unresolved_staging_cases` calls `find_managed_hash`, whose recursive traversal can enter `DoNot_Scan` after the new backfill. Impact is CRITICAL (`normalize_unresolved_staging_cases`: 4 direct, 60 total, 28 flows; `find_managed_hash`: 3 direct, 9 total, 28 flows).
- Task 3 Ruling: extend Task 3 only far enough to add a fail-fast regression and make the existing startup staging traversal prune/reject `DoNot_Scan`; reuse Task-1 path policy and do not create another scanner. The hard trust boundary in the spec overrides the three-file task sketch. Cost if wrong: the staging normalization helper changes earlier than planned and could miss a legitimate managed candidate, so its focused suite plus full startup/backend suite must pass.
- Task 3: minor (deferred): startup exception log says only “Legacy staging normalization failed” although the transaction also contains location backfill.
- Task 3: minor (deferred): reported focused/full runs contain existing pytest-cache and SQLAlchemy warnings; final merge gate must triage/suppress known noise.
- Task 3: fix round 1/5 (4 original findings addressed, 2 new Important findings open — chained parent symlink bypass; duplicate same-person candidates violate unique location constraint; commits `bbf0bde..61d676e`).
- Task 3: fix round 2/5 (2 addressed, 0 open — chained symlink walker and same-person candidate deduplication; commits `61d676e..4dd08c8`).
- Task 3: complete (commits `de730a3..4dd08c8`, review clean with 2 deferred minors).
- Task 4 BASE: `4dd08c82c2d83422784c9684250ada118f16cc48`.
- Task 4 impact: `StagingAllocationService.allocate_photo` MEDIUM (7 direct test callers, 0 processes); `FileOrganizer.organize_scanned_photo` LOW (1 direct production caller, 2 total); `FileOrganizer._person_directory` LOW (3 direct, 1 organizer flow); `FilesystemOperationJournal.prepare` LOW (1 direct test caller); `EVENT_TYPES` LOW (0 callers/processes). No HIGH/CRITICAL result.
- Task 4 additional impact warning: `move_file`/`move_ingested_photo` rate HIGH; journal `rollback`, `reconcile_file`, and generic `export` rate CRITICAL transitively (up to 28 graph processes), while the relevant direct callers are only 1–3. Ruling: do not edit move/rollback core; allow only narrow backward-compatible journal payload/reconcile/export changes required by the plan, preserving signatures and existing recovery behavior. Cost if wrong: generic-name graph over-attribution may hide a real recovery consumer, so focused crash/retry/reconciliation tests and the full backend suite are mandatory.
- Task 4: minor (deferred): organizer still exposes unused `additional_person_ids`, weakening the explicit-locations-only interface; final review must triage after Task 5 routing.
- Task 4 Ruling: reviewer reproduced deletion of different-hash bytes and leakage because the journal cannot distinguish intended from actually-created copies. Override the earlier no-rollback-edit limit only as narrowly necessary to make rollback validate content hash and act on persisted actual mutations; keep signatures/backward compatibility and do not change move semantics. The durability/data-loss invariant overrides the protective scope ruling. Cost if wrong: generic rollback fan-out may regress startup recovery, so every legacy/new reconciliation path plus full suite must pass.
- Task 4: fix round 1/5 (6 addressed, 0 open — destination symlink guard, forbidden persisted journals, actual-copy reconciliation, durable mixed states, complete desired-copy verification, truthful location events; commits `1a685ac..c0675ee`).
- Task 4: complete (commits `4dd08c8..c0675ee`, review clean).
- Note: Task 4 of the library completion plan still needs its interrupted scoped re-review before it is declared complete (plan paused for local HTTP transport migration).
- Task 5 BASE: `792452671ebaf8483b8602b9e6900cf8e81c0c16` (after local HTTP transport migration `7924526`).
- Task 5 impact: `_iter_scan_files` LOW (1 direct caller, 0 processes); `ingest_file` LOW (1 direct caller, 0 processes); `start_scan` LOW (0 callers, 0 processes); `_run_scan` LOW (0 callers, 0 processes).
- Task 5: complete (commit `719d1be`). `start_scan` validates forbidden paths against `is_forbidden_path`, `_run_scan` unions configured excludes with `managed_scan_exclusions` during normal scan and `DoNot_Scan` during force rescan, `is_excluded` uses normalized paths, and post-ingestion allocation was removed from `IngestionService.ingest_file` to route allocation solely through `BackendApi._run_scan` via `StagingAllocationService`. 41 focused tests passed, 196 backend tests passed, 104 frontend tests passed.
- Task 6 BASE: `719d1be6ca09633e8b15d0ea1485ffec4249a46a`.
- Task 6 impact: `PhotoIdentityAssignment` MEDIUM; `remove_existing_photo` LOW; `remap_staging_references` LOW; `IngestionService.ingest_file` LOW; `BackendApi._run_scan` LOW. No HIGH/CRITICAL result.
- Task 6: complete (commit `91c2420`). Added `authority` column to `PhotoIdentityAssignment` with migration and model updates; `remove_existing_photo` converts manual `SubclusterMember` rows to `PhotoIdentityAssignment(..., authority="manual")`, drops only non-manual assignments, faces, bodies, orphan embeddings, and retains the logical `Photo`, `PhotoLocation`, and manual identity assignments; `_run_scan` coalesces input files by SHA-256 hash when `force_reprocess=True`; `IngestionService.ingest_file` / `_ingest_video` reuses existing `photo` on force rescan. 52 focused tests passed, 200 backend tests passed, 1 skipped.
- Task 7 BASE: `91c2420f57635c91be8f1aeeadad4b455b8015ff`.
- Task 7 impact: `_validate_person_name` LOW; `update_person` LOW; `FilesystemOperationJournal` LOW direct, CRITICAL transitively due to startup/recovery audit paths (`reconcile_file`, `rollback`); `PhotoLocation` models/services.
- Task 8 BASE: `b2928646b5a3eebfa1934bafeec253457a16d7a4`.
- Task 8 impact: `_run_scan` LOW; `ScanProgressPresenter.FormatSummary` LOW; `RenamePersonHelperAsync` LOW. No HIGH/CRITICAL result.
- Task 8: complete (commit `68a34d3`). Added additive `copied`, `unknown`, `no_face`, `noFace` placement counters to `BackendApi` operation progress dictionaries and `_run_scan` loop/terminal updates; extended `OperationDto` with `Copied`, `Unknown`, `NoFace`; updated `ScanProgressPresenter.FormatSummary` to display placement counters; updated `RenamePersonHelperAsync` to reload persons on success and retain edit text on failure; 29 backend HTTP tests passed, 105 frontend tests passed, frontend Release build clean with 0 warnings 0 errors.
- Task 9 BASE: `68a34d310ea0a2bbfe3db996849b2bb50e181d2f`.
- Task 9 impact: `BackendApi.start_refinement` LOW; `test_end_to_end_library_invariants` LOW. No HIGH/CRITICAL result.
- Task 9: complete. Added `backend/tests/test_library_workflow.py` proving end-to-end library workflow (loose photos routed to display-name folders, multi-person copies for group photo, `Unknown` vs `No_Face`, instrumented `DoNot_Scan` filesystem protection, manual authority preservation on force rescan, atomic person rename to `Cẩm Nhung`); added `test_end_to_end_library_invariants` to `test_end_to_end_spec.py`; aligned `start_refinement` schema with `REQUIRED_OPERATION_FIELDS`; updated `facevault-spec-checklist.md`; 211 backend tests passed (1 skipped, 0 failed), 105 frontend tests passed, frontend Release build succeeded with 0 warnings 0 errors.


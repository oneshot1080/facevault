# Task 4 Report — Single identity-to-path allocation gate

## Status

Implemented and verified on `master` from `4dd08c8`. The allocation service now owns all identity-to-directory decisions; the organizer accepts only explicit desired locations and a durable journal.

Commit: `1a685ac feat: allocate logical media by display name`

## Files

- `backend/facevault/core/staging_allocation_service.py`
- `backend/facevault/engine/organizer.py`
- `backend/facevault/core/filesystem_operation.py`
- `backend/facevault/core/event_types.py`
- `backend/tests/test_staging_allocation_service.py`
- `backend/tests/test_organizer.py`

## Implementation

- Added frozen `DesiredLocation` and `StagingAllocationService.desired_locations()`.
- Desired locations union active face/subcluster membership, active-person `PhotoIdentityAssignment` evidence, and explicit additional IDs; confirmed people are stable-sorted by `person_id` and use validated `display_name` directories.
- No face maps to `No_Face`; faces without a confirmed identity map to `Unknown`.
- `FileOrganizer.organize_scanned_photo()` no longer queries identities or chooses person/system destinations. It rejects missing explicit locations, missing journals, and all `DoNot_Scan` sources/destinations/known rows.
- Same-byte destinations are reused idempotently; different-byte collisions keep the existing file and use the existing suffix policy. Filesystem comparisons use actual SHA-256 bytes; logical location/event metadata retains `Photo.file_hash`.
- Allocation persists/reconciles `PhotoLocation`, preserves an already-valid canonical projection, updates `Photo.file_path`, emits requested location events, and retains `photo_organized` for startup commit reconciliation.
- Journal payloads now include desired destinations, obsolete locations, and physical content hash. Rollback removes only intended newly-created copies and restores moves. `complete_allocations()` removes obsolete same-hash copies only after a valid desired copy exists; different-hash and last-valid-copy paths are retained. Startup reconciliation completes committed cleanup and rolls back only uncommitted operations.
- Added `photo_location_created`, `photo_location_removed`, and `person_directory_renamed` event types.
- Removed the organizer's `_person_directory` / marker identity-policy path and the allocation service's superseded `_allocation_person_ids` helper.

## GitNexus impact

Pre-edit recorded impacts:

- `allocate_photo`: MEDIUM — 7 direct callers, all allocator/tests; 0 processes.
- `organize_scanned_photo`: LOW — 1 direct production caller, 2 total.
- `_person_directory`: LOW — 3 direct callers, 1 organizer flow.
- `FilesystemOperationJournal.prepare`: LOW — 1 direct test caller.
- `EVENT_TYPES`: LOW — 0 callers/processes.

Additional impacts were run before every other existing production symbol edited. `move_file` / `move_ingested_photo` returned HIGH, so they were not edited. Generic journal names `rollback`, `reconcile_file`, and `export` returned CRITICAL transitive fan-out through 28 graph processes; per parent ruling, `rollback` was not edited and only backward-compatible payload/reconciliation/export changes required for Task 4 were made. Their direct surfaces are journal startup/tests and `_persist`; focused crash/reconciliation tests plus the full backend suite gate them.

Final `detect_changes(scope="all")`: 6 changed files, 40 indexed changed symbols, 30 affected symbols, graph risk CRITICAL. Inspection found only the expected allocation, organizer, durable-journal/startup reconciliation, Staging resolution, and event logging surfaces. The broad process list is caused by stale/generic `rollback` and `export` symbol fan-out; no gRPC traversal/orchestration files changed.

## TDD evidence

All commands used `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe` and an isolated `D:\tmp\pytest-facevault-task4-*` base temp. `-p no:cacheprovider` avoided repository cache writes.

1. Desired-location policy RED:
   `python -m pytest tests\test_staging_allocation_service.py -q --basetemp D:\tmp\pytest-facevault-task4-red1`
   Result: 2 failed, 9 passed; both failures were missing `desired_locations`.
2. Desired-location GREEN:
   focused two-node command with `-p no:cacheprovider` and `...-green1`
   Result: 2 passed.
3. Allocation rows/events/retry/collision/forbidden RED:
   focused four-node command and `...-red2`; after correcting a missing test-only `Path` import, failures were missing `PhotoLocation` rows/events, suffix duplication, and missing forbidden-path rejection.
4. Allocation GREEN:
   same four nodes with `...-green2b`
   Result: 4 passed.
5. Post-commit cleanup mutation RED:
   reverted obsolete cleanup and ran three focused cleanup/reconciliation/last-copy nodes with `...-red3b`
   Result: 3 failed for retained obsolete copies / incorrectly retired last-copy journal.
6. Cleanup/rollback GREEN:
   four cleanup and rollback nodes with `...-green3`
   Result: 4 passed.
7. Late-copy crash RED:
   `pytest tests\test_staging_allocation_service.py::test_late_copy_failure_journal_removes_copy_created_before_failure ...-red4`
   Result: 1 failed; the second copy leaked after bytes were written but before the copy call returned.
8. Late-copy crash GREEN:
   same node with `...-green4`
   Result: 1 passed; intended copy paths remain journaled until the copy phase fully succeeds.
9. Legacy logical-hash compatibility RED:
   `pytest tests\test_organizer.py::test_organizer_uses_actual_bytes_for_collision_safety_with_legacy_logical_hash ...-red5`
   Result: 1 failed with `source_hash_mismatch`.
10. Root-cause GREEN:
    legacy-hash node plus the previously failing gRPC staging node with `...-green5`
    Result: 2 passed.
11. Journal gate RED/GREEN:
    `test_organizer_rejects_unjournaled_explicit_mutation` with `...-red6` then `...-green6`
    Results: 1 failed, then 1 passed.

Intermediate focused run: 26 passed. The first full suite found the legacy placeholder-hash compatibility issue: 172 passed, 1 failed, 1 skipped. It was fixed at the physical comparison boundary and verified above.

Final focused command:

`python -m pytest tests\test_staging_allocation_service.py tests\test_organizer.py -q -p no:cacheprovider --basetemp D:\tmp\pytest-facevault-task4-focused-verify2`

Result: **28 passed in 0.72s**.

Final full command:

`python -m pytest -q -p no:cacheprovider --basetemp D:\tmp\pytest-facevault-task4-full-verify`

Result: **175 passed, 1 skipped, 3 warnings in 28.33s**, exit 0. The warnings are existing SQLAlchemy warnings in two Staging display tests and one rescan test.

`git diff --check`: exit 0; only Git LF-to-CRLF notices.

## Self-review

- Confirmed no `Person_<id>` construction remains in the allocation/organizer production path.
- Confirmed organizer does not inspect face/person assignments and cannot mutate through the explicit interface without a journal.
- Confirmed journal prepare occurs before move/copy and retains future copy intents across late failures.
- Confirmed desired same-byte paths are reused; different bytes are never overwritten.
- Confirmed obsolete copies remain through DB commit, are removed only by completion/startup reconciliation, and are not removed when they are the last valid copy or their bytes differ.
- Confirmed all source, explicit destination, persisted location, and completion paths are screened against `DoNot_Scan` before media access/mutation.
- Confirmed only the six Task 4 files are staged for commit; unrelated existing `.pytest-*` directories remain untouched.

## Concerns / deferred scope

- GitNexus's final CRITICAL label is transitive over generic `rollback`/`export` names; the direct journal surface is narrow and fully exercised, but the report preserves the warning.
- Task 5 still owns Normal Scan/gRPC orchestration through `StagingAllocationService` and caller commit/complete wiring. No traversal, ingestion, gRPC, or rescan orchestration was changed here.

## Fix Round 1 — Allocation recovery hardening

### Status and commit

Addressed all six blocking review findings in new commit:

`c0675ee fix: harden allocation recovery boundaries`

### Files

- `backend/facevault/core/filesystem_operation.py`
- `backend/facevault/engine/organizer.py`
- `backend/tests/test_organizer.py`
- `backend/tests/test_staging_allocation_service.py`

### Fixes

- Every complete organizer candidate is screened before `exists`, `is_file`, hashing, or copying. A real filename symlink from a person folder into `DoNot_Scan` now returns `forbidden_path` without adopting or reading the protected target.
- Startup reconciliation validates persisted source, primary destination, copy, desired, and obsolete paths as a complete set before filesystem recovery. Any forbidden entry leaves the original journal intact and performs no completion or rollback.
- Copy destinations are collision-resolved again after prepare, the exact actual path is persisted before mutation, and desired destinations are updated when a suffix is selected. Rollback deletes a recorded copy only when its physical SHA-256 matches the operation hash; different bytes remain conflict-visible. Copy and move signatures/legacy move semantics remain backward compatible.
- Startup reconciliation now completes committed work and rolls back pending work in memory, with one final durable journal persist. An interruption between those phases leaves the original pending intent recoverable.
- Obsolete cleanup requires every desired physical location to exist with the expected hash before deletion or journal retirement.
- Location reconciliation snapshots path, role, person ID, and row content hash before mutation. Path or metadata changes emit truthful removed and created payloads, including same-path `person_copy` to `canonical` changes.

### GitNexus impact and change detection

Pre-edit impacts:

- `FileOrganizer.organize_scanned_photo`: LOW — 1 direct caller, 0 processes.
- `FileOrganizer._copy_file`: LOW — 1 direct caller, 1 organizer process.
- `FilesystemOperationJournal.update`: LOW — 1 direct test caller, 0 processes.
- `FileOrganizer` class fallback: LOW — 4 direct dependents, 0 processes.
- `FilesystemOperationJournal` class fallback: LOW — 3 direct dependents, 0 processes.
- `FilesystemOperationJournal.rollback`: CRITICAL — 2 direct callers and 28 transitive graph processes; this is the controller-approved generic journal fan-out.
- `FilesystemOperationJournal.reconcile_file`: CRITICAL — 2 direct callers and the same 28 startup/service processes; this is the controller-approved startup recovery surface.

The index did not yet contain the newly introduced private organizer helpers or `complete`; symbol-specific impact returned UNKNOWN/not found. The class fallbacks above were run. `node .gitnexus/run.cjs analyze` could not refresh the index because Node is not installed in the environment. No new unrelated HIGH/CRITICAL result appeared.

Final `detect_changes(scope="all")`: 4 changed files, 12 indexed changed symbols, 31 affected symbols, CRITICAL graph risk. Inspection found the expected organizer allocation path plus durable journal rollback/startup reconciliation. The graph still reports stale removed organizer helpers and broad generic `rollback`/`export` flows; no Task 5 traversal, gRPC, ingestion, or rescan file changed.

### Strict TDD evidence

All commands used `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe`, `PYTHONPATH=.`, and only `D:\tmp\pytest-facevault-task4-fix-*` base temp directories.

Focused RED command:

`python -m pytest tests/test_organizer.py::test_organizer_rejects_filename_symlink_into_do_not_scan_before_access tests/test_staging_allocation_service.py::test_reconcile_keeps_forbidden_persisted_operations_unresolved tests/test_staging_allocation_service.py::test_failed_allocation_reconcile_removes_actual_collision_copy_only tests/test_staging_allocation_service.py::test_reconcile_interruption_does_not_lose_pending_intent tests/test_staging_allocation_service.py::test_complete_requires_every_desired_copy_before_obsolete_cleanup tests/test_staging_allocation_service.py::test_location_role_change_emits_truthful_removed_and_created_payloads --basetemp D:\tmp\pytest-facevault-task4-fix-red -q`

Result: **6 failed** in 0.65s. Failures reproduced, respectively, symlink adoption, protected-copy deletion, planned/actual collision drift, lost pending intent, premature obsolete deletion, and missing role-change events.

First GREEN command: the same six nodes with `--basetemp D:\tmp\pytest-facevault-task4-fix-green1 -q`.

Result: **5 passed, 1 failed** in 0.41s. The remaining failure was test setup assuming planned copies remained in `copied_destinations`; the fixed journal deliberately records no uncreated copy there. The injection was corrected to use `desired_destinations`, preserving the collision-after-prepare scenario.

Remaining GREEN command:

`python -m pytest tests/test_staging_allocation_service.py::test_failed_allocation_reconcile_removes_actual_collision_copy_only --basetemp D:\tmp\pytest-facevault-task4-fix-green2 -q`

Result: **1 passed** in 0.15s.

Focused recovery/allocation command:

`python -m pytest tests/test_staging_allocation_service.py tests/test_organizer.py --basetemp D:\tmp\pytest-facevault-task4-fix-focused1 -q`

Result: **34 passed** in 0.97s.

Full backend command:

`python -m pytest tests --basetemp D:\tmp\pytest-facevault-task4-fix-full -q`

Result: **181 passed, 1 skipped, 4 warnings** in 17.29s, exit 0. Three SQLAlchemy warnings are existing staging/rescan warnings; the fourth is the environment's repository cache permission warning.

`git diff --check`: exit 0; only Git LF-to-CRLF notices.

### Self-review

- Confirmed exact filename symlinks and all persisted journal path fields hit the hard boundary before media access or mutation.
- Confirmed prepare precedes each copy mutation, records the collision-resolved actual path, and rollback requires the operation hash before unlinking.
- Confirmed startup reconciliation performs no intermediate journal persist, so injected interruption cannot erase pending recovery state.
- Confirmed cleanup retains obsolete media until all desired person copies are valid and preserves different-hash/last-valid files.
- Confirmed event payloads use immutable old row metadata for removals and emit same-path role/person/hash transitions.
- Confirmed `move_file`, `move_ingested_photo`, Task 5 orchestration, and deferred `additional_person_ids` were not changed.
- Confirmed the commit contains only the four Fix Round 1 files; unrelated existing `.pytest-*` directories remain untracked and untouched.

### Concerns

- GitNexus remains stale because the environment has no Node runtime; its CRITICAL label is the acknowledged generic recovery fan-out, and focused crash/reconciliation plus the full backend suite cover that boundary.
- The full suite retains the pre-existing SQLAlchemy warnings noted above; no new functional failure or Task 4 concern remains.

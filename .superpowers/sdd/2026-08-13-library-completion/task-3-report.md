# Task 3: safe logical-location backfill

## Outcome

Implemented an idempotent, bounded inventory that groups physical paths by the existing unique SHA-256 `Photo`, preserves `Photo.file_path` as the deterministic canonical projection, and never moves media. Startup invokes it once after schema v3 and before legacy staging normalization. The hard `DoNot_Scan` boundary is also enforced in the pre-existing staging hash finder; its recursive traversal prunes the boundary before descent.

## Implementation

- Added `LocationMigrationSummary(created, skipped, missing, conflicts)` and `backfill_photo_locations(session, output_dir)`.
- Inventories only each `Photo.file_path`, immediate files in active display-name and legacy `Person_<id>` directories, `Unknown`, and `No_Face`; arbitrary directories and nested files are ignored.
- Reuses `sha256_file`, Task-1 path/name policy, current SQLAlchemy session ownership, and direct JSON `EventLog` conventions.
- Selects canonical paths in the required order: valid existing projection, lowest active person ID, `Unknown`, `No_Face`, normalized lexical path.
- Emits idempotent `data_error` rows for missing projections, ambiguous legacy person folders, content-hash conflicts, and path ownership conflicts.
- Replaced staging finder's unprunable `Path.rglob` with stdlib `os.walk`, pruning `DoNot_Scan` before descent while preserving all other recursive candidates.
- Removed `forbidden.resolve()` from `is_forbidden_path`; safe sibling checks no longer stat the forbidden boundary, while lexical descendants and resolved-candidate aliases remain protected.

No file was moved, copied, renamed, deleted, previewed, or otherwise mutated by the backfill.

## Impact analysis

- `init_db`: **CRITICAL**, exact; 14 direct callers, 59 total impacted symbols, 28 startup/RPC flows. This was the pre-approved blast radius; the only change is one backfill call between existing journal reconciliation and staging normalization.
- `Photo.file_path`: **LOW**, exact; 0 graph dependents.
- `normalize_unresolved_staging_cases`: **CRITICAL**, exact; 4 direct, 60 total, 28 flows. Inspected only; not edited.
- `find_managed_hash`: **CRITICAL**, exact; 3 direct, 9 total, 28 flows. Extension explicitly approved to repair the hard trust-boundary violation.
- `is_forbidden_path`: **LOW**, exact; 1 direct dependent, 0 processes. The failing instrumentation proved the old helper stat'ed `DoNot_Scan` while checking safe siblings.

No unexpected unrelated HIGH/CRITICAL symbol was edited.

## TDD evidence

All commands ran from `backend` with `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe` and the mandated real-filesystem base temp.

### RED — location module absent

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_location_migration.py -q --basetemp D:\tmp\pytest-facevault
```

Result: collection failed with `ModuleNotFoundError: No module named 'facevault.core.location_migration'` (`1 error in 0.22s`).

### RED — pre-existing staging traversal entered `DoNot_Scan`

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_staging_case_migration.py::test_find_managed_hash_never_operates_beneath_do_not_scan -q --basetemp D:\tmp\pytest-facevault
```

Result: `1 failed`; fail-fast instrumentation reported `stat touched DoNot_Scan` from `find_managed_hash`'s `output_dir.rglob('*')` path (`0.19s`). Two earlier sandboxed attempts could not recreate the mandated `D:\tmp` base directory; the same exact command was rerun with filesystem permission and produced the intended behavioral RED.

### GREEN — forbidden traversal regression

Same single-test command: `1 passed, 1 cache warning in 0.06s`.

### GREEN — location migration

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_location_migration.py -q --basetemp D:\tmp\pytest-facevault
```

Result: `5 passed, 1 cache warning in 0.26s`. This includes real temporary files, SHA-256 grouping, fail-fast `DoNot_Scan` instrumentation, bounded immediate-child behavior, exact first-run counters, deterministic fallback, second-run `created == 0`, diagnostic events, and startup ordering.

The startup test was tightened to drop `photo_locations` before `init_db`; its fresh rerun passed (`1 passed in 0.25s`), proving schema v3 exists before backfill and locations exist before normalization on both startup runs.

### GREEN — required focused suites

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_location_migration.py tests/test_schema_migration.py tests/test_staging_case_migration.py tests/test_library_paths.py -q --basetemp D:\tmp\pytest-facevault
```

Result: `19 passed, 1 cache warning in 0.77s`.

### Full backend

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest -q --basetemp D:\tmp\pytest-facevault
```

Result: `157 passed, 1 skipped, 4 warnings in 35.04s`. After tightening the startup fixture to begin without the v3 table, the final-tree rerun was `157 passed, 1 skipped, 4 warnings in 32.07s`. Three SQLAlchemy warnings and the repository `.pytest_cache` permission warning pre-existed; test databases and media remained under `D:\tmp\pytest-facevault`.

## GitNexus detect_changes

The final `detect_changes(scope="all")` reported 7 mapped changed symbols, 109 affected symbols, 7 changed files, and CRITICAL risk. The risk is the expected `init_db` startup/RPC fan-out. The only other mapped execution flow is `Ensure_preview -> find_managed_hash -> _sha256`, part of the approved staging safety extension. No flow outside database startup/RPC and staging media was reported. GitNexus did not map symbols inside the two newly created, not-yet-indexed files; manual diff review includes them. Adjacent `managed_scan_exclusions`, `_sha256`, and existing staging tests were line-map artifacts, not edited bodies.

## Files

- `backend/facevault/core/location_migration.py`
- `backend/facevault/db/database.py`
- `backend/tests/test_location_migration.py`
- `backend/facevault/core/staging_media_service.py`
- `backend/tests/test_staging_case_migration.py`
- `backend/facevault/core/library_paths.py`
- `.superpowers/sdd/2026-08-13-library-completion/task-3-report.md`

## Self-review and concerns

- One SHA-256 still maps to one logical `Photo`; no new `Photo` is created.
- Location inserts respect both unique path and unique `(photo_id, person_id)` constraints and are deterministic across reruns.
- Data-error events are exact-JSON deduplicated, so repeated startup does not append the same diagnostic.
- Forbidden paths are rejected before `is_file`, `iterdir`, `scandir`, `stat`, `open`, or hash calls. The staging walker prunes the literal boundary before evaluating path policy.
- No production commit or test touched the configured real library; all media fixtures were temporary.
- Remaining warnings are unrelated existing test-suite warnings. No functional concern remains for Task 3.

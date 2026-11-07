# Task 2: one-logical-media physical locations

## Implementation

- Added `PhotoLocation` as a sibling SQLAlchemy model. It stores a required logical `photo_id`, unique physical `path`, location `role`, optional `person_id`, the content hash, and creation time. `Photo.file_path` is unchanged.
- Raised `CURRENT_SCHEMA_VERSION` to 3.
- Added migration 3. It uses only idempotent `CREATE TABLE/INDEX IF NOT EXISTS` statements, records version 3 once, and emits one `schema_migration` event. It neither hashes nor enumerates the filesystem.
- Added model coverage for one canonical and one person copy for the same logical photo, and v2-to-v3 migration coverage that preserves the existing photo and remains idempotent.

## TDD evidence

RED command (from `backend`):

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_models.py tests/test_schema_migration.py -q --basetemp D:\tmp\pytest-facevault
```

Result: `2 failed, 4 passed`. The intended failures were `hasattr(models, "PhotoLocation") == False` and no schema-version-3 row. An earlier collection-only import failure was corrected by making the test assert model presence before retrieving it.

GREEN focused command (from `backend`):

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_models.py tests/test_schema_migration.py tests/test_migration.py -q --basetemp D:\tmp\pytest-facevault
```

Result: `7 passed, 1 warning in 0.27s`.

Full backend command (from `backend`):

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest -q --basetemp D:\tmp\pytest-facevault
```

Result: `151 passed, 1 skipped, 4 warnings in 28.04s`.

## Files

- `backend/facevault/db/models.py`
- `backend/facevault/db/migrations/versioned.py`
- `backend/tests/test_models.py`
- `backend/tests/test_schema_migration.py`
- This report

## Impact and review

- Pre-edit GitNexus impact: `Photo` was HIGH (25 direct callers, lower-bound) and `init_db` CRITICAL (6 direct callers, 28 startup/RPC flows); neither was changed. `apply_migrations` was LOW, with zero direct callers/processes.
- `detect_changes(scope="all")`: 4 changed implementation/test files, zero affected execution flows, LOW risk. Its line-based mapping lists adjacent model symbols as touched because the new class shifts source lines; manual diff review confirms no edits to them.
- `git diff --check` exited successfully.

## Self-review and concerns

- Model and migration indexes agree: unique path, photo lookup, and unique `(photo_id, person_id)`.
- The migration event is guarded by the version-row check, so a second call produces neither a duplicate row nor event.
- Existing full-suite warnings are unrelated SQLAlchemy test warnings. Pytest also warned it could not update the pre-existing repository `.pytest_cache`; all test databases used the mandated `D:\tmp\pytest-facevault` base temp.

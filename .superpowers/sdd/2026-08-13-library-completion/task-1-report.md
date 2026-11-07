# Task 1 report — library path isolation and DoNot_Scan protection

Commit: `f47afa7 test: isolate library paths and protect do not scan`

## Implementation

- Preserved and verified the four user-staged Task-1 files.  `library_paths`
  supplies the shared name validation, `DoNot_Scan` descendant check, and
  managed scan exclusions.  The test session writes `output_dir` to
  `tmp_path / "library"`; production defaults in `config.py` were not changed.
- Reviewed the session fixture: it is the single shared database-session
  fixture and combines a temporary SQLite database, a persisted `AppConfig`
  output path, and the existing engine-disposal fixture without duplicates.
- Corrected the root source in `FileOrganizer._person_directory`: final person
  directories are `output_dir / Person.display_name`; it no longer creates
  `Person_<id>` directories.  The existing ownership marker remains a file
  inside the display-name directory.

## TDD evidence

- The four staged policy/fixture tests predated this cycle and were preserved;
  their focused run passed: `5 passed`.
- RED: after changing only the organizer regression expectation,
  `python.exe -m pytest tests/test_organizer.py::test_person_directory_uses_display_name_without_person_id_directory -q --basetemp D:\tmp\pytest-facevault`
  failed because `_person_directory` returned `Person_42` instead of `Alice`.
- GREEN: the minimum organizer correction made the same regression and the
  complete organizer file pass: `5 passed`.

## Test commands and results

All backend commands used `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe`,
`PYTHONPATH=.`, and `--basetemp D:\tmp\pytest-facevault` from `backend`.

| Command | Result |
| --- | --- |
| `-m pytest tests/test_library_paths.py tests/test_pytest_runtime.py -q` | `5 passed` |
| `-m pytest tests/test_library_paths.py tests/test_pytest_runtime.py tests/test_organizer.py -q` | `10 passed` |
| `-m pytest tests/test_ingestion_service.py tests/test_staging_allocation_service.py -q` | `26 passed` |
| `-m pytest -ra --disable-warnings` | `146 passed, 1 skipped` (the opt-in production-model integration) |

The first full rerun saw stale locked disposable SQLite files in the external
pytest base directory.  After inspecting it and removing only
`D:\tmp\pytest-facevault`, the clean full run above passed.  No command
accessed the real user library.

## GitNexus evidence

- `validate_folder_sets`: LOW — 2 direct callers, 1 affected process
  (`UpdateFolders`).
- `Config`: MEDIUM — 10 direct importers, no affected process.  `config.py`
  was intentionally unchanged.
- `_person_directory`: LOW — 3 direct callers, 1 affected process.  The
  changed step is `organize_scanned_photo -> _person_directory ->
  _ensure_person_marker`.
- Both modified legacy organizer tests had LOW impact with no callers.
- `detect_changes(scope="all")`: six expected Task-1 files, medium aggregate
  risk, and only the organizer process above affected.  The process trace was
  reviewed before commit.

## Files changed

- `backend/facevault/core/library_paths.py`
- `backend/facevault/engine/organizer.py`
- `backend/tests/conftest.py`
- `backend/tests/test_library_paths.py`
- `backend/tests/test_organizer.py`
- `backend/tests/test_pytest_runtime.py`

## Self-review and concerns

- `git diff --check` and `git diff --cached --check` reported no whitespace
  errors.  The final diff is limited to the six files above; unrelated
  untracked pytest artifact directories were left untouched.
- The clean full suite has no product-contract failures.  Pytest emitted its
  existing cache-write warnings under the sandbox, but test execution and its
  external base directory were successful.

## Fix Round 1

### Changes

- `FileOrganizer._person_directory` now calls
  `validate_person_directory_name` before it constructs a directory or writes
  its ownership marker.  Persisted reserved names such as `DoNot_Scan` and
  invalid traversal names now raise `ValueError` without filesystem writes.
- `is_forbidden_path` first compares normalized lexical absolute paths (which
  retain a `DoNot_Scan` symlink component), then compares resolved paths.  This
  blocks both paths written through the protected symlink and aliases resolving
  into it.

### TDD evidence and covering tests

- RED:
  `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest tests/test_library_paths.py::test_do_not_scan_symlink_boundary_remains_forbidden tests/test_organizer.py::test_person_directory_rejects_invalid_persisted_name_before_writing -q --basetemp D:\tmp\pytest-facevault`
  produced `3 failed`: the symlink boundary returned `False`, and the two
  persisted-name cases did not raise.
- GREEN:
  `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest tests/test_library_paths.py tests/test_organizer.py -q --basetemp D:\tmp\pytest-facevault`
  produced `11 passed, 1 warning in 0.18s`.
- The symlink test creates `output_dir / DoNot_Scan` as an actual Windows
  directory symlink.  It skips only where directory symlink creation is not
  available; it executed and passed in this run.

### GitNexus impact and review

- `is_forbidden_path`: LOW — 1 direct caller (the policy test), 0 processes.
- `validate_person_directory_name`: LOW — 1 direct caller, 0 processes.
- `_person_directory`: LOW — 3 direct callers, 1 organizer flow.
- Required pre-edit evidence: `Config.output_dir`
  (`Method:backend/facevault/config.py:Config.output_dir#0`) LOW — 0 direct
  callers, 0 processes; shared `session` fixture LOW — 0 callers, 0
  processes.  No code change was made for that evidence.
- `detect_changes(scope="all")`: four expected source/test files, medium
  aggregate risk, with only `organize_scanned_photo -> _person_directory ->
  _ensure_person_marker` affected.  The trace was inspected.

### Concerns

- Focused pytest still emitted the pre-existing sandbox cache-write warning;
  it did not affect the tests or isolated test database.

Commit: `415bc4c fix: enforce library path boundaries`

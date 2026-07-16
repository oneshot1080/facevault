# Task 1 report: typed staging media schema and migration

## RED/GREEN evidence

- RED: `PYTHONPATH=. C:\\Users\\Admin\\miniconda3\\envs\\gpu_env\\python.exe -m pytest tests/test_staging_case_migration.py -v` failed during collection with `ModuleNotFoundError: facevault.core.staging_case_migration` before production code existed.
- GREEN: `PYTHONPATH=. C:\\Users\\Admin\\miniconda3\\envs\\gpu_env\\python.exe -m pytest tests/test_staging_case_migration.py tests/test_models.py tests/test_schema_migration.py tests/test_config.py -v -p no:cacheprovider --basetemp D:\\tmp\\facevault-staging-pytest` passed: **8 passed in 0.41s**.
- The test command required approved unsandboxed execution because the sandbox denied pytest temporary-directory creation under `D:\\tmp`; this did not alter product code.

## Changes

- Added nullable typed media/review fields and unresolved-list index to `StagingItem`.
- Added `PhotoIdentityAssignment` with photo/person lookup indexes.
- Added idempotent schema version 2 migration.
- Added `Config.staging_preview_dir`, defaulting to `Path.home() / ".facevault" / "staging-previews"`.
- Added deterministic normalization for open legacy records. It retains every record, marks invalid JSON as `data_error`, uses only system tags, and only relinks a missing photo after SHA-256 equality inside the managed output directory. It never sets `resolution`.
- `body_hint` entries create a `PhotoIdentityAssignment` when their media and person references are available; the migration does not change embeddings, subclusters, exemplars, or thresholds.

## Self-review and impact

- GitNexus upstream impact: `StagingItem` was **HIGH** risk (25 direct dependents, 3 affected frontend staging flows); the model change is additive. `Config` and `apply_migrations` were LOW risk.
- Pre-commit `detect_changes` reported low risk with no affected execution flows.
- The migration scans only files inside `output_dir`, excludes the preview directory, and compares candidate bytes to the stored original SHA-256 hash.

## Concerns

- Existing legacy rows whose `file_hash` is not a content SHA-256 (for example old path-derived fallback hashes) remain unresolved rather than being relinked unsafely.
- Suggested-person-merge payloads without media references remain open and unresolved, preserving the case for review.

## Commit

- `8dd65e65f399b4d4406f286c49d504886d2bbcb5` — Add typed staging case migration

## Review-fix addendum

- RED: the new candidate-subcluster and startup-orchestration regression tests failed before the fix: `candidate_subcluster_id` left `StagingItem.subcluster_id` empty and startup did not normalize the legacy item.
- GREEN: `PYTHONPATH=. C:\\Users\\Admin\\miniconda3\\envs\\gpu_env\\python.exe -m pytest tests/test_staging_case_migration.py tests/test_schema_migration.py tests/test_models.py tests/test_config.py -v -p no:cacheprovider --basetemp D:\\tmp\\facevault-staging-pytest` passed: **10 passed in 0.49s**.
- Normalization now maps `candidate_subcluster_id`. `init_db` invokes it after versioned migrations with `Config.output_dir` and `Config.staging_preview_dir`, uses a short-lived transaction, and logs/rolls back rather than blocking startup on a legacy-data failure.
- GitNexus impact for `init_db` was **CRITICAL** (6 direct callers, 28 affected processes); the pre-commit change detection likewise reported critical startup-flow reach. The hook is deliberately narrow, post-schema, and idempotent: a verified managed photo remains `relinked` on later starts.

## Body-hint integrity fix

- RED: the SQLite-foreign-keys regression failed because a stale `body_hint` inserted `PhotoIdentityAssignment(photo_id=1, person_id=999, body_id=998, face_id=997)`. The resulting integrity error rolled back normalization of the unrelated valid staging item.
- GREEN: `PYTHONPATH=. C:\\Users\\Admin\\miniconda3\\envs\\gpu_env\\python.exe -m pytest tests/test_staging_case_migration.py tests/test_schema_migration.py tests/test_models.py tests/test_config.py -v -p no:cacheprovider --basetemp D:\\tmp\\facevault-staging-pytest` passed: **11 passed in 0.54s**.
- Body hints now require an existing person and every supplied body/face relation to exist and belong to the referenced photo before creating an assignment. An invalid relation remains open with typed safe media data, `source_state=data_error`, and only the `data_error` system tag; no assignment is inserted. Other records retain their transaction and normalize normally.

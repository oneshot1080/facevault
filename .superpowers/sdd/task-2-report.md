# Task 2 report: Durable previews and source recovery

## Delivered

- Added `StagingMediaService` with durable generated previews under the configured staging-preview directory, face crops, image thumbnails, and video first-frame previews.
- Added source resolution that preserves cached previews when the canonical source disappears and only hash-relinks within managed output.
- Added replacement review policy: <=0.30 accepted, (0.30, 0.40] confirmation required, and >0.40 rejected. Different-hash replacement paths are stored on the staging payload and never overwrite `Photo.file_path` or `Photo.file_hash`.
- Added audit event types for preview generation, source relinking, and replacement attachment.
- Updated legacy migration to avoid storing a canonical/original source path as `preview_path` and to reuse the managed-output-only hash lookup.

## TDD evidence

- RED: `python -m pytest tests/test_staging_media_service.py -v` initially failed collection with `ModuleNotFoundError: facevault.core.staging_media_service` before implementation.
- RED: after adding the video-first-frame test, it failed with `assert (None is not None)` before video support.
- GREEN: `python -m pytest tests/test_staging_media_service.py tests/test_staging_case_migration.py -q --basetemp D:\tmp\pytest-staging-media -p no:cacheprovider` completed with `10 passed in 0.74s` using `gpu_env`.

## Notes

- The standard sandbox prevents pytest from creating temporary directories; verification used the approved elevated runner with an explicit `D:\tmp` basetemp.
- GitNexus found `validate_event_type` to have LOW upstream risk (one direct caller, two affected flows). The worktree index did not contain the new Task-1 migration symbols, so its impact result was UNKNOWN; the migration change is restricted to reuse of the same managed-output hash semantics.

## Review follow-up

- Added resolved-path containment for hash relinking: an entry discovered under managed output is rejected if resolving it escapes that directory, including symlinks.
- Added a symlink-escape regression test that skips when Windows does not permit symlink creation, plus threshold-boundary and confirmed-replacement attachment coverage.
- GREEN: `11 passed, 1 skipped` for the media and migration focused suites under `gpu_env`; the symlink test was skipped on this Windows environment because symlink creation was unavailable.

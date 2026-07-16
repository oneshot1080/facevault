# Task 3 report — staging allocation planner

## Delivered

- Added `StagingAllocationService` with `allocate_photo` and `allocate_group`.
- Allocation reads the Task 2 `StagingMediaService` source resolution, moves the canonical confirmed identity once, and copies for additional photo-level evidence without changing recognition memberships.
- Ingest calls the planner after face assignment for images and videos.
- New staging records include typed photo, face, and subcluster links so the planner can use the media resolver.
- Force rescan preserves unresolved cases and tags them `scan_result_changed` instead of deleting them.

## TDD evidence

- RED: `gpu_env` pytest run of `backend/tests/test_staging_allocation_service.py` failed as expected with `ModuleNotFoundError: facevault.core.staging_allocation_service` for both required allocation behaviors.
- GREEN: final focused GPU-environment run:

  `PYTHONPATH=backend C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests/test_staging_allocation_service.py backend/tests/test_ingestion_service.py::test_ingest_allocates_confirmed_photo_immediately backend/tests/test_rescan_service.py -q --basetemp D:\tmp\pytest-facevault-task3 -p no:cacheprovider`

  Result: `7 passed in 0.57s`.

## Impact review

Pre-edit GitNexus upstream impact was LOW for `assign_face_to_subclusters`, `IngestionService.ingest_file`, `_ingest_video`, and `FileOrganizer.move_ingested_photo`. Pre-commit `detect_changes` found six affected `IngestPhotos` flows and reported HIGH aggregate risk; focused regression coverage above passed.

## Limitation handed to Task 4

The rescan foundation retains an unresolved item with `scan_result_changed` when it cannot safely remap old face/subcluster evidence to the replacement scan. It does not implement the later resolver/bulk/dismiss routing or an automatic remap; those ownership points are in `grpc_server.py` and were explicitly deferred to Task 4.

## Review follow-up

- RED: reverse-ID canonical allocation and typed-link-only rescan regressions both failed: the photo path was moved from Nhung to Ha, and the typed-only unresolved case received no preservation tag.
- GREEN: `backend/tests/test_staging_allocation_service.py` plus `backend/tests/test_rescan_service.py` passed with `8 passed in 0.54s` under `gpu_env`.
- The planner now preserves an existing managed `Photo.file_path` as canonical and creates copies only for other identities. Rescan preservation now recognizes payload and typed references, then clears all dangling typed links.

## Final review follow-up

- RED: unresolved-only ingest remained canonical in `Unknown` after Ha was confirmed.
- GREEN: `backend/tests/test_staging_allocation_service.py` passed with `4 passed in 0.25s` under `gpu_env`.
- A managed path is now preserved only when its parent is one of the currently confirmed person directories. `Unknown` is therefore promoted to the first confirmed identity while a confirmed canonical such as Nhung remains stable.

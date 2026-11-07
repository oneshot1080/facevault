# Task 1 resume report

Status: **BLOCKED — focused GREEN verification was interrupted; no commit was made.**

## Changes currently present

- `backend/facevault/service/grpc_server.py`
  - `_staging_payload_for_display` now overwrites display-only `preview_path` from the resolved current `Photo.file_path` and adds `preview_unavailable = not Path(photo.file_path).is_file()`.
  - When no photo resolves, it returns `preview_path = ""` and `preview_unavailable = True`.
  - The projection is not written back to `payload_json`.
- `backend/facevault/core/ingestion_service.py`
  - `ingest_file` records `(Face, detector_face)` pairs in `accepted_faces` only after persisting a face.
  - Body linking and subcluster assignment iterate those accepted pairs rather than zipping persisted records with all detections.
- Existing user-added regression tests remain in:
  - `backend/tests/test_grpc_staging.py`
  - `backend/tests/test_ingestion_service.py`

## Test evidence

- Controller-provided RED evidence:
  - `& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_grpc_staging.py -q`
  - Expected failure: staging preview retained `obsolete/path.jpg`.
- Resume RED evidence:
  - Initial sandbox run of `tests/test_ingestion_service.py` could not access `C:\Users\Admin\AppData\Local\Temp\pytest-of-Admin`.
  - Elevated run with the required interpreter completed: `7 passed, 2 failed`.
  - The new filtered-detection regression failed before the production change. The other failure, `test_ingest_corrupt_image_returns_corrupt_result`, is unrelated (expired SQLAlchemy instance/session binding).
- GREEN attempt:
  - `& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_grpc_staging.py tests/test_ingestion_service.py -q`
  - Interrupted after 114 seconds by the controller. No fresh GREEN result is available.
  - A subsequent process check showed no running `python` process.

## Impact analysis

Pre-edit GitNexus impact results were LOW for both symbols:

- `_staging_payload_for_display`: one direct caller (`GetStagingItems`), one affected process.
- `IngestionService.ingest_file`: one direct caller (`IngestPhotos`), one affected process.

## GitNexus detect_changes

`detect_changes({scope: "all"})` reported 5 changed symbols, 6 affected ingestion processes, and HIGH risk. This includes the working tree's unrelated generated/frontend changes; no generated binary or unrelated artifact was edited or staged for Task 1.

## Self-review

- Diff is limited to the two required production files plus the two Task 1 regression-test files.
- `git diff --check` reported only pre-existing frontend generated-file whitespace issues, not Task 1 files.
- No files were staged or committed because GREEN verification was interrupted.

## Review-fix addendum (2026-07-15)

### Completed code/test changes

- `backend/facevault/service/grpc_server.py`
  - Invalid `payload_json` now returns the display-safe projection:
    `{"review_reason": "invalid_payload", "preview_path": "", "preview_unavailable": True}`.
  - Valid payloads continue to derive preview metadata from the current resolved `Photo`, without persisting the projection.
- `backend/facevault/core/ingestion_service.py`
  - Added the missing `Any` import required by `accepted_faces: list[tuple[Face, Any]]`.
- `backend/tests/test_grpc_staging.py`
  - Added `test_staging_invalid_payload_has_no_preview`, asserting invalid JSON streams `review_reason="invalid_payload"`, `preview_path=""`, and `preview_unavailable is True`.
- `backend/tests/test_ingestion_service.py`
  - Strengthened the filtered-detection regression by pre-seeding a one-member active subcluster whose exemplar equals the accepted detection embedding. It asserts the ingested face is assigned to that existing subcluster, its member count becomes two, only one subcluster remains, and no new person is created. The historic `zip(face_records, detected_faces)` behavior would instead pass the rejected zero embedding, miss this subcluster, and create a new one.

### Exact test evidence for this addendum

- RED test command attempted with the requested interpreter:
  `& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_grpc_staging.py -q -k invalid_payload`
  from `backend`.
- First result: pytest was blocked during fixture setup by `PermissionError: [WinError 5] Access is denied: 'C:\\Users\\Admin\\AppData\\Local\\Temp\\pytest-of-Admin'`; the test body did not run.
- An escalated retry was requested solely to allow pytest Temp creation. It was aborted by the controller after 299.7 seconds; it produced no test result.
- Per controller direction, no further tests were run after the abort. Therefore there is no fresh GREEN result for these two added regressions in this addendum.

### Scope and verification status

- Production edits remain restricted to `grpc_server.py` and `ingestion_service.py`; regression edits remain restricted to the two Task 1 test files. This report is the only requested non-code artifact modified.
- No staging or commits were performed.

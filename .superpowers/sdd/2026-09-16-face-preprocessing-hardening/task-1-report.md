# Task 1 report — BGR contract and embedding isolation

## Scope

Changed only Task 1 implementation/tests plus this report. `build.ps1` was already modified in the shared worktree and was not changed, staged, or committed.

## GitNexus impact (upstream, before edits)

| Symbol | Risk | Direct callers | Affected flows |
| --- | --- | ---: | --- |
| `FaceEngine` | MEDIUM | 8 imports | none indexed |
| `FaceEngine.analyze_image` | LOW | 1 | `recover_database` |
| `FaceEngine.analyze_video` | LOW | 2 | `recover_database` |
| `FaceEngine.analyze_video_multiple_faces` | LOW | 0 | none |
| `IngestionService` | MEDIUM | 5 imports | none indexed |
| `IngestionService._ingest_video` | LOW | 1 | `ingest_file` |
| `IngestionService.ingest_file` | MEDIUM | 14 | none indexed |
| `load_active_subclusters_with_exemplars` | LOW | 4 | `ingest_file`, `auto_classify_staging` |

No HIGH or CRITICAL result occurred. The index was refreshed before analysis.

## RED

First focused run could not start because the shared `backend/.pytest_tmp` was locked (`WinError 5`); it was not a contract failure. Re-ran with an isolated base temp directory:

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_face_engine_video.py tests/test_ingestion_service.py tests/test_loader.py -q -p no:cacheprovider --basetemp 'C:\Users\Admin\AppData\Local\Temp\facevault-task1-red-002'
```

Result: `6 failed, 18 passed in 1.02s`.

- `FaceEngine.detect_faces` was missing.
- Video frames arrived channel-swapped at the fake app.
- Still/video persistence used `version_tag == "latest"` instead of `"bgr-v1"`.
- Ingestion sent no BGR image to the engine contract.
- Loader lacked the model-version parameter/filter.

The separate predecessor-deprecation test also failed as expected:

```text
FAILED test_ingest_creates_bgr_version_and_deprecates_active_predecessor
assert None is not None
```

## GREEN

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_face_engine_video.py tests/test_ingestion_service.py tests/test_loader.py -q -p no:cacheprovider --basetemp 'C:\Users\Admin\AppData\Local\Temp\facevault-task1-green-002'
```

```text
25 passed in 0.91s
```

Full backend verification was also run with the same interpreter and an isolated temp directory. It stopped at an unrelated HTTP acceptance startup timeout:

```text
38 passed, 1 failed
FAILED tests/test_http_acceptance.py::test_end_to_end_http_acceptance
_queue.Empty after waiting 25 seconds for the spawned HTTP server readiness line
```

## Diff self-review

- `FaceEngine.detect_faces()` is the single InsightFace boundary and forwards BGR unchanged; still and both video paths use it.
- HEIC RGB decoding is converted once to BGR; ordinary OpenCV decoding remains BGR.
- New embeddings use `FaceEngine.MODEL_VERSION_TAG == "bgr-v1"`; initial creation deprecates active predecessor `buffalo_l` versions.
- Both online assignment call sites pass the current model ID; the loader preserves its old no-filter behavior when the optional ID is omitted.
- Existing assignment fixtures were explicitly tagged `bgr-v1`, while the new loader regression proves old vectors are excluded.
- `git diff --check` completed without whitespace errors.

## Detect changes and commit

`detect_changes(scope="staged")` was run immediately before commit: 20 changed symbols in 7 files, 5 affected ingestion/recovery processes, MEDIUM risk. All affected paths are expected Task 1 still/video ingestion and regression-test scope. The commit is `HEAD` with message `fix: correct InsightFace BGR preprocessing`.

## Fix round 1

### GitNexus impact

| Symbol | Risk | Direct callers |
| --- | --- | ---: |
| `BackendApi.auto_classify_staging` | LOW | 0 |
| `BackendApi.run_gpu_benchmark` | LOW | 0 |
| `FaceEngine.benchmark` | LOW | 0 |
| `load_active_subclusters_with_exemplars` | LOW | 4 |

No HIGH or CRITICAL result occurred.

### RED

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_loader.py tests/test_face_engine_video.py tests/test_backend_api.py -q -p no:cacheprovider --basetemp 'C:\Users\Admin\AppData\Local\Temp\facevault-task1-r1-red-001'
```

```text
5 failed, 5 passed in 0.48s
```

Expected failures proved that loader trusted a mismatched `Face.model_version_id`, auto-classify accepted both an unversioned target and mismatched exemplar, and both benchmark paths bypassed `detect_faces`.

### GREEN

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_loader.py tests/test_face_engine_video.py tests/test_backend_api.py -q -p no:cacheprovider --basetemp 'C:\Users\Admin\AppData\Local\Temp\facevault-task1-r1-green-001'
```

```text
10 passed in 0.29s
```

`test_http_acceptance.py` was retried once with an isolated temp directory and reproduced the existing readiness failure: `1 failed in 25.22s`, `_queue.Empty` waiting 25 seconds for the spawned server's readiness line.

### Diff review, detect changes, and commit

- Loader now requires both `Face.model_version_id` and `Embedding.model_version_id` to match when filtering.
- `auto_classify_staging` obtains exemplars by each target embedding's version and skips unversioned target/group vectors.
- The only remaining direct `_app.get` is inside `FaceEngine.detect_faces`; both benchmark callers use that boundary.
- `detect_changes(scope="staged")`: 6 changed symbols, 4 affected auto-classify flows, MEDIUM risk; all are expected.
- This report is deliberately local-only and removed from Git tracking. The round-1 fix commit is `HEAD` with its dedicated message.

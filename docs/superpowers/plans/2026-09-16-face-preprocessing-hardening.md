# Face Pre-processing Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Correct and harden face preprocessing without losing distinct faces from images or videos.

**Architecture:** Route all InsightFace calls through a BGR-only `FaceEngine` API, isolate corrected embeddings by model version, apply explicit quality gates, and represent each video identity once. Keep the existing database schema and existing scan/force-rescan workflow.

**Tech Stack:** Python 3.10, OpenCV, NumPy, InsightFace `buffalo_l`, SQLAlchemy, pytest.

**Spec:** `docs/superpowers/specs/2026-09-16-face-preprocessing-hardening-design.md`

## Global Constraints

- Work directly on `master`; do not create a worktree or branch.
- Do not modify the user's existing uncommitted `build.ps1` change.
- Use `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe`; do not install, remove, or upgrade XPU/GPU packages.
- Add no dependency and no database table.
- Before editing a symbol, run GitNexus `impact({target, direction: "upstream", repo: "facevault"})`; warn the controller before any HIGH/CRITICAL edit.
- Before every commit, run GitNexus `detect_changes({scope: "compare", base_ref: "master", repo: "facevault"})` and review the affected symbols/flows.
- Follow TDD: add one focused failing test, observe the expected failure, make the minimum implementation, then rerun it.
- Agents must commit only their own files and must never stage `build.ps1`.

---

### Task 1: Establish the BGR input contract and isolate corrected embeddings

**Files:**
- Modify: `backend/facevault/engine/face_engine.py`
- Modify: `backend/facevault/core/ingestion_service.py`
- Modify: `backend/facevault/core/loader.py`
- Modify: `backend/tests/test_ingestion_service.py`
- Modify: `backend/tests/test_loader.py`
- Modify: `backend/tests/test_face_engine_video.py`

**Interfaces:**
- Produce: `FaceEngine.detect_faces(image_bgr: np.ndarray) -> list`
- Produce: `FaceEngine.MODEL_VERSION_TAG = "bgr-v1"`
- Produce: `load_active_subclusters_with_exemplars(session, model_version_id: int | None = None)`

- [x] Add a failing test whose fake app records the exact pixel array and assert `detect_faces()` receives and forwards BGR unchanged.
- [x] Add failing ingestion/video tests asserting no `cv2.COLOR_BGR2RGB` conversion occurs before the fake app and new embeddings use version tag `bgr-v1`.
- [x] Add a failing loader test with old/new model-version exemplars and assert passing the new model ID excludes the old vector.
- [x] Run the three focused test files and confirm failures are caused by the missing contract/version filter.
- [x] Add `detect_faces()`, replace direct `_app.get()` calls in still/video analysis, and leave HEIC output converted once into BGR.
- [x] Create or select `ModelVersion(model_name="buffalo_l", version_tag="bgr-v1")`; mark other active `buffalo_l` versions deprecated when this version is first created.
- [x] Pass the current model ID to the loader wherever online assignment loads exemplars.
- [x] Run focused tests, then all backend tests.
- [x] Run GitNexus `detect_changes`, stage only Task 1 files, and commit `fix: correct InsightFace BGR preprocessing`.

### Task 2: Make quality filtering reject unusable face crops and store pose correctly

**Files:**
- Modify: `backend/facevault/core/quality.py`
- Modify: `backend/facevault/core/ingestion_service.py`
- Modify: `backend/tests/test_quality.py`
- Modify: `backend/tests/test_ingestion_service.py`

**Interfaces:**
- Produce: `calculate_quality_score(image, bbox, pose: tuple[float, float] | None) -> float`
- Constants: `MIN_FACE_SIDE = 48`, `MIN_LAPLACIAN_VARIANCE = 20.0`

- [x] Add failing tests proving a crop below 48 pixels or below Laplacian variance 20 returns `0.0`, and missing pose does not receive the frontal-pose bonus.
- [x] Add a failing ingestion test proving InsightFace pose `[pitch, yaw, roll]` is stored as `pose_pitch=pitch` and `pose_yaw=yaw`.
- [x] Run focused tests and confirm the existing weighted score admits at least one rejected case.
- [x] Clip the bbox before measuring it, apply the two hard gates, accept `pose=None`, and retain the existing weighted score only after the gates pass.
- [x] Correct pose extraction/storage; do not add roll to the schema.
- [x] Run focused tests and all backend tests.
- [x] Run GitNexus `detect_changes`, stage only Task 2 files, and commit `fix: enforce face quality gates`.

### Task 3: Preserve distinct overlapping faces

**Files:**
- Modify: `backend/facevault/core/linker.py`
- Modify: `backend/tests/test_linker.py`

**Interfaces:**
- Preserve: `suppress_overlapping_faces(faces, threshold=0.90) -> tuple[list, list]`
- Duplicate rule: IoU `> 0.90` and cosine similarity `> 0.98`; missing embeddings never qualify as duplicates.

- [ ] Add a failing test with overlapping boxes and orthogonal embeddings; assert both faces are kept.
- [ ] Add a failing test with near-identical boxes and embeddings; assert only the higher-confidence detection is kept.
- [ ] Run the tests and confirm the old IoU-only logic fails the distinct-face case.
- [ ] Add the minimum finite, zero-norm-safe cosine comparison and update the default IoU threshold.
- [ ] Run focused tests and all backend tests.
- [ ] Run GitNexus `detect_changes`, stage only Task 3 files, and commit `fix: preserve distinct overlapping faces`.

### Task 4: Persist one representative per video identity

**Files:**
- Modify: `backend/facevault/engine/face_engine.py`
- Modify: `backend/facevault/core/ingestion_service.py`
- Modify: `backend/tests/test_face_engine_video.py`
- Modify: `backend/tests/test_ingestion_service.py`

**Interfaces:**
- Produce: `FaceEngine.analyze_video_faces(video_path: Path) -> list[FaceResult]`
- Grouping rule: normalized cosine distance `<= 0.35`
- Representative rule: highest quality score in the group, then largest bbox as tie-breaker.

- [ ] Add failing engine tests: repeated embeddings across frames return one result; orthogonal embeddings return two results.
- [ ] Add a failing ingestion test asserting a two-identity video creates two `Face`, `Embedding`, and assignment records.
- [ ] Run focused tests and confirm the current largest-face-only implementation fails.
- [ ] Implement one shared eleven-frame sampling loop, quality-filter each detection, group embeddings online by cosine distance, and return one representative per group.
- [ ] Make `_ingest_video()` persist and assign every returned representative; remove unconditional `quality_score=1.0`.
- [ ] Keep `analyze_video()` as a compatibility wrapper returning the best item from `analyze_video_faces()`.
- [ ] Run focused tests and all backend tests.
- [ ] Run GitNexus `detect_changes`, stage only Task 4 files, and commit `fix: preserve identities in video ingestion`.

### Task 5: Regression and release verification

**Files:**
- Modify only tests if a regression test is missing; do not change production behavior in this task.

- [ ] Run `python -m pytest backend/tests -q` with `PYTHONPATH=D:\python\facevault\backend` in `gpu_env`.
- [ ] Run the production-model test with `FACEVAULT_RUN_PRODUCTION_E2E=1` when local `buffalo_l` weights are present; record an explicit skip otherwise.
- [ ] Run `powershell -ExecutionPolicy Bypass -File .\build.ps1` without editing it.
- [ ] Run GitNexus `detect_changes({scope: "compare", base_ref: "5c8835c5", repo: "facevault"})` and verify only preprocessing, ingestion, tests, spec, and plan flows changed.
- [ ] Inspect `git status --short` and confirm the pre-existing `build.ps1` modification remains unstaged/uncommitted.
- [ ] Commit any test-only addition as `test: cover preprocessing regressions`; create no empty commit.

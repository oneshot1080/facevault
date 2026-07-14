# Video Folder Scan Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Recognize video files during a folder scan using eleven transient frames at 2%, 10%, …, 98%.

**Architecture:** `_iter_scan_files` discovers configured video extensions. `IngestionService.ingest_file` dispatches a video to a focused `_ingest_video` path which calls the existing `FaceEngine.analyze_video`, persists a representative face/embedding, and reuses normal subcluster assignment.

**Tech Stack:** Python 3.10, OpenCV, InsightFace, SQLAlchemy, gRPC, pytest.

## Global Constraints

- Supported videos: `.mp4`, `.avi`, `.mov`, `.mkv`, `.flv`.
- Sample exactly eleven ratios: `0.02, 0.10, …, 0.90, 0.98`.
- Frames stay in memory and never become files or staging previews.
- One video produces at most one representative Face record.

---

### Task 1: Include videos in scan discovery

**Files:**
- Modify: `backend/facevault/service/grpc_server.py`
- Test: `backend/tests/test_grpc_ingest.py`

**Interfaces:** `_iter_scan_files(...)` yields supported image and video `Path` objects.

- [ ] **Step 1:** Add a failing nested-directory test that expects `.mp4` and `.mov` but excludes unsupported `.txt`.
- [ ] **Step 2:** Run `python -m pytest tests/test_grpc_ingest.py -q`; verify the new test is RED.
- [ ] **Step 3:** Import `VIDEO_EXTENSIONS` and use it for file eligibility in `_iter_scan_files`.
- [ ] **Step 4:** Rerun the module; verify GREEN.

### Task 2: Persist representative video recognition

**Files:**
- Modify: `backend/facevault/core/ingestion_service.py`
- Test: `backend/tests/test_ingestion_service.py`

**Interfaces:** `IngestionService.ingest_file(video_path)` routes video suffixes to `_ingest_video(video_path, file_hash, batch_id)` and returns a Photo.

- [ ] **Step 1:** Add a failing test with a fake `analyze_video` result; assert one video Photo, Face, and Embedding are persisted.
- [ ] **Step 2:** Run the focused test and verify RED.
- [ ] **Step 3:** Implement the video route, model-version/embedding persistence, assignment, and event logging without materializing frames.
- [ ] **Step 4:** Run all ingestion tests and verify GREEN.

### Task 3: Verify exact sampling and regression suite

**Files:**
- Test: `backend/tests/test_yolo_engine.py` or a new focused FaceEngine video test

- [ ] **Step 1:** Add a fake `cv2.VideoCapture` test that asserts `FaceEngine.analyze_video` seeks the exact eleven frame indices derived from the agreed ratios.
- [ ] **Step 2:** Run focused tests and verify GREEN.
- [ ] **Step 3:** Run gRPC ingestion and ingestion-service modules together.
- [ ] **Step 4:** Run `git diff --check` and GitNexus `detect_changes` before handoff.

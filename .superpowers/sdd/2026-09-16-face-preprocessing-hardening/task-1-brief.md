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

- [ ] Add a failing test whose fake app records the exact pixel array and assert `detect_faces()` receives and forwards BGR unchanged.
- [ ] Add failing ingestion/video tests asserting no `cv2.COLOR_BGR2RGB` conversion occurs before the fake app and new embeddings use version tag `bgr-v1`.
- [ ] Add a failing loader test with old/new model-version exemplars and assert passing the new model ID excludes the old vector.
- [ ] Run the three focused test files and confirm failures are caused by the missing contract/version filter.
- [ ] Add `detect_faces()`, replace direct `_app.get()` calls in still/video analysis, and leave HEIC output converted once into BGR.
- [ ] Create or select `ModelVersion(model_name="buffalo_l", version_tag="bgr-v1")`; mark other active `buffalo_l` versions deprecated when this version is first created.
- [ ] Pass the current model ID to the loader wherever online assignment loads exemplars.
- [ ] Run focused tests, then all backend tests.
- [ ] Run GitNexus `detect_changes`, stage only Task 1 files, and commit `fix: correct InsightFace BGR preprocessing`.


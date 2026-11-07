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


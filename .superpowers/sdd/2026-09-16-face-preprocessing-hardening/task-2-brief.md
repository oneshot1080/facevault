### Task 2: Make quality filtering reject unusable face crops and store pose correctly

**Files:**
- Modify: `backend/facevault/core/quality.py`
- Modify: `backend/facevault/core/ingestion_service.py`
- Modify: `backend/tests/test_quality.py`
- Modify: `backend/tests/test_ingestion_service.py`

**Interfaces:**
- Produce: `calculate_quality_score(image, bbox, pose: tuple[float, float] | None) -> float`
- Constants: `MIN_FACE_SIDE = 48`, `MIN_LAPLACIAN_VARIANCE = 20.0`

- [ ] Add failing tests proving a crop below 48 pixels or below Laplacian variance 20 returns `0.0`, and missing pose does not receive the frontal-pose bonus.
- [ ] Add a failing ingestion test proving InsightFace pose `[pitch, yaw, roll]` is stored as `pose_pitch=pitch` and `pose_yaw=yaw`.
- [ ] Run focused tests and confirm the existing weighted score admits at least one rejected case.
- [ ] Clip the bbox before measuring it, apply the two hard gates, accept `pose=None`, and retain the existing weighted score only after the gates pass.
- [ ] Correct pose extraction/storage; do not add roll to the schema.
- [ ] Run focused tests and all backend tests.
- [ ] Run GitNexus `detect_changes`, stage only Task 2 files, and commit `fix: enforce face quality gates`.


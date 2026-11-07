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


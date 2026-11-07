### Task 1: Correct staging preview projection and filtered-face correlation

**Files:**
- Modify: `backend/facevault/service/grpc_server.py:108-142`
- Modify: `backend/facevault/core/ingestion_service.py:230-370`
- Modify: `backend/tests/test_grpc_staging.py`
- Modify: `backend/tests/test_ingestion_service.py`

**Produces:** Every serialized staging item has `preview_path` equal to the current `Photo.file_path` and `preview_unavailable` equal to `not Path(photo.file_path).is_file()`. `IngestionService` pairs accepted `Face` records with their original detector objects.

- [ ] Write failing staging regression tests. Seed a `Photo`, create a `StagingItem` whose JSON deliberately has an obsolete `preview_path`, change `photo.file_path` to an existing moved file, and assert streamed payload has the moved path. Add a missing-file case asserting `preview_unavailable is True`.
- [ ] Run `pytest backend/tests/test_grpc_staging.py -q` and confirm it fails because the old `setdefault` preserves the obsolete payload path and no availability field exists.
- [ ] Replace `payload.setdefault("preview_path", photo.file_path)` with unconditional assignment from the queried `Photo`; add `preview_unavailable`. For no associated photo, set `preview_path` to `""` and `preview_unavailable` to `True`. Do not persist this display-only projection back to `payload_json`.
- [ ] Write a filtered-detection regression test. Construct detector output where the first detection is below `DETECT_CONF_MIN` and the second has a unique bbox/embedding; assert the persisted accepted face is linked/assigned using the second detection.
- [ ] Replace both loops that zip `face_records` with `detected_faces` by a local `accepted_faces: list[tuple[Face, Any]]`, appended only after a `Face` is persisted. Use it for body linking and subcluster assignment.
- [ ] Run `pytest backend/tests/test_grpc_staging.py backend/tests/test_ingestion_service.py -q` and confirm it passes.
- [ ] Commit only Task 1 source/tests. Do not stage or commit pre-existing generated binary/cache changes, other plan documents, or `.superpowers` artifacts.

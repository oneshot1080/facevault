# Task 2: Force flag in ingestion and gRPC scan

Read the approved requirements in `docs/superpowers/plans/2026-07-16-force-rescan.md` Task 2 and `docs/superpowers/specs/2026-07-16-force-rescan-design.md`. Task 1 is complete in commits 11636a0..85cac00 and provides `remove_existing_photo(session, file_path, file_hash)` and `rebuild_subclusters(session, subcluster_ids)` in `backend/facevault/core/rescan_service.py`.

Implement only Task 2: extend `IngestionService.ingest_file(file_path, batch_id=None, force_reprocess=False)`, preserve normal skip behavior, use the cleanup/rebuild helpers for force mode, propagate `request.force_reprocess` through `PhotoManagementServicer.IngestPhotos`, and emit batch-tagged `photo_force_rescanned` with old/replacement photo IDs and rebuilt subcluster IDs. Preserve rollback safety: if fresh decode/ingestion fails, the old Photo graph must remain. Cover with focused ingestion and gRPC tests, then run the full backend suite.

Follow AGENTS.md impact-before-edit and detect_changes-before-commit. Do not alter frontend or unrelated untracked plans. Write `.superpowers/sdd/force-rescan-task-2-report.md` with status, commit hash, exact tests/output, and concerns. Commit with `feat: support forced photo reprocessing`.

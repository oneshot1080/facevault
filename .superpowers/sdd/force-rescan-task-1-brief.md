# Task 1: Rebuildable recognition graph cleanup

Read the full plan at `docs/superpowers/plans/2026-07-16-force-rescan.md` and the approved spec at `docs/superpowers/specs/2026-07-16-force-rescan-design.md`. Implement only Task 1.

Create `backend/facevault/core/rescan_service.py` with `RescanRemovalResult`, `remove_existing_photo(session, file_path, file_hash)`, and `rebuild_subclusters(session, subcluster_ids)`. Remove only the matching Photo graph and unresolved staging references, preserve Person rows, and rebuild member count, up to eight deterministic exemplars, pairwise cosine mean/std, and inactive empty clusters. Integrate the helper into ingestion only as needed for its API, without adding the force flag yet. Add focused tests in `backend/tests/test_rescan_service.py` covering graph cleanup and statistics.

Global constraints: preserve custom_threshold; use threshold formula 0.32 below five members and `clamp(intra_mean - 1.5 * intra_std, 0.20, 0.42)` at five or more; no model training; do not modify unrelated untracked plans.

Write report to `.superpowers/sdd/force-rescan-task-1-report.md` with status DONE, commit hash, tests, and concerns. Commit the task when complete with `feat: add force rescan graph cleanup`.

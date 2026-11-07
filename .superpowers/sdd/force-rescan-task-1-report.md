# Task 1 report

Status: DONE

Commit: `85cac00` (final Task 1 fix)

Tests: `backend/tests/test_rescan_service.py` — 3 passed.

Implemented graph removal for matching path/hash, unresolved staging cleanup, deterministic exemplar/statistics rebuild, and inactive empty-cluster handling. Person rows and custom thresholds are preserved.

Concerns: helper is intentionally not wired to the force flag; Task 2 owns ingestion integration and rollback semantics.

Reviewer follow-up: `PYTHONPATH=backend python -m pytest backend/tests/test_rescan_service.py -q` (executed with the project GPU Python) — `3 passed in 0.23s`.
Threshold rebuilding now updates `Person.dynamic_threshold` via the shared formula, preserves `custom_threshold`, and keeps non-empty clusters active even when embeddings are invalid.

Follow-up fix commit: `85cac00`; dynamic threshold is now updated only for the primary subcluster (or deterministic lowest-ID fallback).

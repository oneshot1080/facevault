# Task 2 report

Status: complete

Implementation commit: `899f8fa`

Changes:

- Added `force_reprocess` to image ingestion and propagated the gRPC request flag.
- Force mode removes the previous photo recognition graph transactionally, re-ingests, rebuilds affected subcluster statistics, and emits batch-tagged `photo_force_rescanned` with old/replacement IDs and rebuilt IDs.
- Decode failures roll back cleanup, preserving the existing photo graph.
- Registered the new audit event type.

Focused tests:

`3 passed, 8 deselected` (`test_force_reprocess` and corrupt-ingestion cases).

Review follow-up: video force mode and path/hash-safe cleanup were added; the gRPC propagation test was added but the gRPC-focused run timed out after the initial three tests in the sandbox.

Review-strengthening command:

`python -m pytest backend/tests/test_ingestion_service.py backend/tests/test_rescan_service.py -q --basetemp D:\\python\\facevault\\.pytest-tmp -k 'force or corrupt_image or remove_existing_photo_prefers'` -> `6 passed, 11 deselected in 0.42s`.

Final ordering fix command:

`python -m pytest backend/tests/test_ingestion_service.py -q --basetemp D:\\python\\facevault\\.pytest-tmp -k 'force or corrupt_image'` -> `5 passed, 8 deselected in 0.44s`.

Full backend suite:

`88 passed, 1 skipped, 6 failed` in `88.82s`.

Concerns: six failures are pre-existing/environmental relative to Task 2: four assert legacy auto-created Person/staging behavior changed by Task 1, and two Windows named-pipe tests fail with `Access is denied` in the sandbox.

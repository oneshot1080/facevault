# Force-rescan regression report

## Scope

Updated legacy assertions to match the approved identity workflow: unmatched
faces create `Subcluster` records with `person_id = NULL` and
`status = "unidentified"`, plus `unidentified_group` staging items. No
temporary `Person_<face_id>` records are created during ingestion. A person is
created only after explicit user resolution.

## Updated tests

- `test_assign_new_subcluster`: verifies no temporary person and an
  `unidentified_group` staging item.
- `test_ingest_triggers_online_assignment`: verifies online assignment creates
  an unidentified group without a person.
- `test_ingest_image_extracts_faces_and_bodies`: verifies accepted unmatched
  face staging.
- `test_ingest_refine_merge_and_undo_flow`: verifies refinement leaves groups
  unresolved, verifies their memberships and staging payloads, then creates a
  person explicitly before exercising merge/undo.

## Verification

- Affected tests: **4 passed**.
- Full backend suite: **98 passed, 1 skipped** in 142.43 seconds.

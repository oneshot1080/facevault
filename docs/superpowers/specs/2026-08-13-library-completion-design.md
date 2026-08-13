# FaceVault Library Completion Design

## Goal

Complete FaceVault as an offline Windows photo and video library organizer for
`TONG_HOP_ANH`. Loose media is classified by confirmed identity, uncertain
identity decisions remain in Staging, physical files are organized into
human-readable person folders, and all filesystem/database changes remain
auditable, reversible, and crash-safe.

## Product invariants

- One SHA-256 content hash represents one logical media record, even when full
  physical copies exist in several person folders.
- Person folders use `Person.display_name`. `Person_<id>` is never a final
  library folder or user-visible identity name.
- Renaming a person renames the physical folder. A case-insensitive destination
  collision rejects the entire rename; it never implies a merge.
- A media item with several confirmed people has one canonical file and one
  complete physical copy for every additional confirmed person.
- `Unknown` contains media with at least one detected face but no confirmed
  identity.
- `No_Face` contains media for which no face is detected.
- `DoNot_Scan` is a hard boundary. FaceVault must not enumerate, hash, index,
  preview, read as recognition evidence, move, copy, rename, or delete anything
  inside it, including during Force Rescan.
- User decisions are authoritative. Normal Scan and Force Rescan must preserve
  manual assignments until the user explicitly changes or removes them.
- Filesystem changes are applied directly; this design does not add a dry-run
  or preview mode.

## Logical media and physical locations

`Photo` remains the logical media record and is deduplicated by content hash.
Add a normalized location model:

```text
PhotoLocation
  location_id
  photo_id
  path
  role: canonical | person_copy | replacement
  person_id: nullable
  content_hash
  created_at
```

Each `Photo` has exactly one active canonical location. It may have any number
of `person_copy` locations, with at most one active location per person.
`replacement` records source provenance while a missing-source Staging case is
being recovered; an accepted replacement is promoted through the allocation
planner rather than becoming a second logical `Photo` with the same hash.

`Photo.file_path` is retained during migration as a compatibility projection of
the canonical location. New allocation and source-recovery logic reads
`PhotoLocation`; compatibility callers continue to see the canonical path until
the legacy field can be removed in a later, separately approved migration.

Database constraints enforce unique normalized paths and unique active
`(photo_id, person_id)` person copies. Application validation uses
case-insensitive Windows path comparison.

## Managed directory model

The configured output root contains:

```text
<output_root>/
  <person display name>/
  Unknown/
  No_Face/
  DoNot_Scan/
```

Managed directories are discovered from active Person display names plus the
three system names. Normal Scan always excludes managed directories regardless
of `scan_depth`. The configured `scan_depth` controls traversal of all other
input directories.

Force Rescan may traverse explicitly selected person, `Unknown`, or `No_Face`
directories. It still rejects `DoNot_Scan` and any descendant before directory
enumeration begins.

Person names are trimmed and validated against Windows filename rules, reserved
device names, trailing dots/spaces, system directory names, and case-insensitive
collisions with existing managed directories. A valid rename changes the
physical directory and all affected location paths through the filesystem
journal. Any failure restores the old directory name and database values.

## Normal Scan

1. Validate input roots, output root, exclusions, and `scan_depth`.
2. Build the managed-directory exclusion set before traversal.
3. Refuse `DoNot_Scan` and descendants at both traversal and operation layers.
4. Enumerate eligible media according to `scan_depth` without entering managed
   directories.
5. Compute SHA-256. Reuse the existing logical media record when the hash is
   known; do not create a duplicate `Photo`.
6. Detect faces and bodies and compute embeddings for accepted faces.
7. Apply existing manual decisions first. AI assignment operates only on
   evidence that has no authoritative user decision.
8. Derive the complete desired location set:
   - no detected face: canonical in `No_Face`;
   - detected face but no confirmed person: canonical in `Unknown`, with an
     unresolved Staging case;
   - one or more confirmed people: canonical in the lowest stable person-ID
     folder and full copies in every additional confirmed person's folder.
9. Prepare one filesystem journal operation containing the canonical move,
   required copies, obsolete managed copies, and database path updates.
10. Apply filesystem operations, commit database state, mark the journal
    complete, then publish terminal scan progress and audit events.

An individual file failure is reported through scan progress and does not abort
unrelated files. The failed file and its prior database state remain intact.

## Force Rescan

Force Rescan is explicitly selected and may enter managed directories except
`DoNot_Scan`.

Physical files with the same SHA-256 are coalesced into one logical media work
item before recognition. Force Rescan snapshots existing recognition data,
manual decisions, Staging references, and physical locations. It rebuilds only
AI-derived faces, embeddings, bodies, memberships, exemplars, and statistics.

Manual assignments remain authoritative. After recognition, the allocation
planner recomputes the complete desired location set and may move the canonical
file between person, `Unknown`, and `No_Face` directories or add/remove person
copies. New destinations are established before obsolete copies are removed.
The last valid physical copy is never deleted.

Unresolved Staging cases are remapped when replacement evidence can be proven.
Otherwise they remain unresolved and receive `scan_result_changed`. Decode,
recognition, filesystem, or database failure restores the previous recognition
graph, Staging references, and location set.

## Staging and manual authority

Staging represents unresolved identity decisions, not custody of a file. A
case references one logical media record and durable preview data. Confirmed
people receive their files immediately even when another face in the same media
remains unresolved.

Assigning or creating a person from Staging records explicit manual evidence,
then invokes the shared allocation planner. Dismiss closes only the identity
case. It does not move or delete media. Manual face assignments, body-hint
confirmations, person merges, and explicit unassignments are recorded as user
events and take precedence over later AI results.

## Filesystem transaction and recovery

All moves, copies, renames, and removals use the existing filesystem journal.
The journal records operation ID, logical media ID, original locations, desired
locations, hashes, created copies, renamed directories, and completion state.

Operations obey these rules:

- Never overwrite a different hash. Resolve filename collisions with the
  existing deterministic suffix policy.
- Retrying an interrupted operation is idempotent.
- A database commit failure removes newly created copies and restores moved or
  renamed paths.
- Startup reconciliation completes or rolls back incomplete operations based
  on committed audit evidence.
- Obsolete copies are removed only after every required destination and the
  database commit are durable.
- No operation can target `DoNot_Scan` or a descendant.

## User interface

- Settings owns input roots, output root, excluded folders, and `scan_depth`.
- Folder Scanner starts Normal Scan and displays truthful processed, ingested,
  skipped, moved/copied, and error counters.
- Identity Manager creates, renames, merges, and deletes identities and starts
  confirmation-gated Force Rescan.
- Rename validation failures preserve the old name and folder and explain the
  exact collision or Windows naming rule.
- Staging displays durable previews, source state, system tags, replacement
  controls, and manual identity actions.
- Scan Activity and History use display names and list every canonical move,
  person copy, `Unknown` placement, `No_Face` placement, rename, and rollback.
- Technical folder identifiers such as `Person_<id>` do not appear in the UI.

## Migration

The migration inventories existing `Photo.file_path` values and managed files,
groups locations by SHA-256, creates one logical media record per hash, and
populates `PhotoLocation`. Existing person-name folders map to active Persons by
case-insensitive display name. `Unknown` and `No_Face` map to their system roles.

Ambiguous folders, unowned `Person_<id>` directories, missing paths, and hash
conflicts are not silently reassigned. They become visible migration/audit
exceptions for user resolution. Migration never enumerates `DoNot_Scan`.

The migration is idempotent and preserves the legacy `Photo.file_path` as the
canonical projection. It does not reorganize files merely to normalize old
records; subsequent scan, Force Rescan, rename, or explicit resolution invokes
the normal planner.

## Error handling

- Missing or unreadable input receives a deterministic scan disposition.
- Permission failures leave the prior media and database state unchanged.
- Name collisions reject rename before filesystem mutation.
- Missing canonical media keeps its Staging case open and requests a source.
- Replacement media is matched to the existing logical record by hash and the
  approved similarity policy; it does not silently create duplicate identity
  evidence.
- Malformed audit or legacy payloads remain visible as `data_error` records.
- Every failed operation records an actionable message without exposing a
  partial success as completed.

## Verification

Automated integration fixtures mirror the real library shape:

```text
library/
  loose-photo.jpg
  loose-video.mp4
  Nhung/
  Ha/
  Unknown/
  No_Face/
  DoNot_Scan/
```

Required acceptance coverage:

- Normal Scan excludes every managed directory at every `scan_depth`.
- Force Rescan enters selected managed directories but never enumerates or
  mutates `DoNot_Scan`.
- No detected face routes to `No_Face`.
- An unidentified detected face routes to `Unknown` and remains in Staging.
- One confirmed person receives the canonical media in the display-name folder.
- Multiple confirmed people receive one canonical file and complete copies.
- Same-hash copies remain one logical media record with multiple locations.
- Rename changes the physical folder and every location path.
- A case-insensitive rename collision is rejected without partial changes.
- Force Rescan reorganizes media while preserving manual decisions.
- Staging resolution updates locations without losing other confirmed copies.
- Commit failure and simulated crash restore database and filesystem state.
- Migration is idempotent and preserves all reachable existing media.
- Backend full tests pass using the configured GPU environment and writable
  external pytest base directory.
- Frontend tests pass and the WinUI Release build completes with zero errors.
- GitNexus change detection contains only migration, scan, recognition,
  allocation, person rename, Staging, protobuf, and corresponding UI/test flows.

## Non-goals

- No cloud sync, multi-user support, or remote recognition service.
- No dry-run mode.
- No symbolic links or shortcuts in place of complete person copies.
- No automatic person merge on folder-name collision.
- No redesign of the recognition models or clustering thresholds unless a
  focused regression proves the current algorithms violate this contract.
- No broad UI rewrite beyond the workflow and diagnostics required here.

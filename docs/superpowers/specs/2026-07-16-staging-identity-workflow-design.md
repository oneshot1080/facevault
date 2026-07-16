# Staging Identity Workflow Design

## Goal

Make Staging Area a reliable workspace for unresolved identity decisions while files are organized immediately for identities already confirmed by scanning or user action.

## Scope

This design replaces the current dependency on a single mutable `Photo.file_path` for preview and staging resolution. It covers unresolved identity cases, source recovery, file allocation, system tags, filtering, force rescan preservation, and migration of existing unresolved items.

## Core model

- A `Photo` has one canonical on-disk location and may have copies in identity folders.
- `PhotoIdentityAssignment` records an identity confirmed for a photo when its evidence is not an active face-subcluster membership.
- At ingest time, the file is moved immediately to the first confirmed person's folder, or to `output_dir/Unknown` when no identity is confirmed. Additional confirmed people receive copies.
- A Staging case represents an unresolved **identity decision**, not custody of a file. More than one case can refer to the same photo.
- An unresolved case never blocks allocation for people already confirmed in that photo.
- Staging media contains a durable preview artifact and typed references to the underlying photo/face/group. JSON remains only for type-specific explanatory data.

## Example

For `A.jpg` containing confirmed Nhung and unresolved X, scan moves the canonical file to `output_dir/Nhung/A.jpg` immediately. The card for X references that photo and asks the user to dismiss, assign X, or create an identity. Assigning X to Ha keeps `Nhung/A.jpg` and copies it to `Ha/A.jpg`. Dismissing X leaves `Nhung/A.jpg` unchanged.

## Media availability and recovery

Each unresolved case has one of these system-derived source states:

- `available`: canonical source path is present.
- `relinked`: the original hash was found at a different managed path and the photo path was repaired.
- `replacement_pending`: no original file was found and the user must provide a replacement before an action that allocates a file can finish.
- `missing`: neither original nor a replacement has been supplied.
- `data_error`: referenced data or payload is invalid.

Preview is generated when a case is created: a face crop for face/group cases, a representative thumbnail for photo-level cases, and a generated video frame for video cases. It is stored in app-managed cache and remains viewable even when the original source disappears. Preview cache is deleted when the case is resolved or dismissed.

Before allocation, the backend first verifies `Photo.file_path`; then searches managed output folders by original file hash and updates the path when found. If neither exists, the case changes to `replacement_pending` rather than failing with a generic source error.

The user may select a replacement file with a different hash. Its face embedding is compared with the staged face: cosine distance at most `0.30` is accepted automatically, `0.30` through `0.40` requires explicit confirmation, and greater than `0.40` is rejected. A replacement is copied from an external location, never moved; a replacement already in managed output may be used in place.

## Allocation rules

All allocation uses one planner. It derives the complete set of confirmed identities in the photo, preserves one canonical managed copy, and creates copies for every other confirmed identity. It never moves a canonical file out of another confirmed person's folder merely because a new staging decision is resolved.

`PhotoIdentityAssignment` provides the second source of confirmed identities: `photo_id`, `person_id`, `evidence_type` (`face`, `body_hint`, or `body_manual`), optional `body_id`/`face_id`, `assignment_method`, and timestamp. A body-hint confirmation creates a `body_hint` assignment and participates in file allocation, but it never creates a face embedding, subcluster membership, exemplar, or recognition-threshold update.

- No confirmed identity: canonical file is in `output_dir/Unknown`.
- One or more confirmed identities: canonical file is in one confirmed person's folder and copies exist for the rest.
- Resolve to an existing/new person: add that person to the allocation set and copy from the available canonical source if they do not already have a managed copy.
- Dismiss: close only that identity case; do not move or delete media.
- Unidentified group resolution: apply the same operation to every distinct photo containing a member of the group.
- If an original is missing but a user-approved replacement is a different photo, allocate the replacement independently; retain the original photo record as missing rather than treating the replacement as identical.

## Staging taxonomy and tags

Existing case types remain (`uncertain_face`, `unidentified_group`, `suggested_person_merge`, `suggested_split`, `body_hint`, `bulk_import_onboarding`) but share the typed media and resolution infrastructure. Resolving a `body_hint` by assign/create creates a user-confirmed `PhotoIdentityAssignment` and then allocates its photo; it must not silently resolve without effect. Bulk-import creation must attach the created person to its subcluster.

Tags are system-derived only. Initial tags include case type, `unidentified`, `low_quality`, `ambiguous_match`, `missing_source`, `replacement_pending`, `preview_unavailable`, `video`, `data_error`, and `scan_result_changed`. There are no user-authored profile tags in Staging.

The Staging UI provides multi-tag filtering with an AND/OR mode selector. It also filters by source state, case type, and creation time. The backend orders unresolved cases deterministically and supports pagination.

## Rescan and migration

Force rescan must preserve unresolved cases. It relinks typed references to replacement faces/groups when possible; otherwise it marks the case `scan_result_changed` for review. It does not silently delete unresolved cases.

Migration processes current unresolved items as follows: parse and normalize valid JSON, derive structured references, attempt hash relinking in managed output, generate cache previews from accessible media, and leave unavailable items in `missing`/`data_error`. It never dismisses existing items automatically.

## Audit and errors

Every relink, replacement decision, allocation move/copy, dismissal, rescan remap, and unresolved failure writes an Identity Manager log entry with photo IDs, case IDs, old/new paths, identity IDs, and reason. Filesystem operations are preflighted and logged as a single allocation result; database resolution is not marked successful when the required file allocation fails.

## Final hardening invariants

- Scan progress is a single locked snapshot shared by ingestion and polling; terminal state is retained until the next scan, and unavailable inputs receive deterministic dispositions.
- Force-rescan keeps unresolved staging references and marks them for review when no safe replacement can be proven. Typed references are remapped only after validation.
- Allocation is journaled and idempotent: canonical moves and identity copies are prepared before database commit, with incomplete operations reconciled on startup.
- Sample hashes are SHA-256 of file bytes. Stable `Person_<id>` directories are ownership-marked; failed operations remove only files created by that operation.
- Settings reject invalid or overlapping paths atomically. Undo checks managed-file existence and content hash, returning explicit conflicts instead of overwriting external changes. Malformed audit payloads remain visible as `data_error` rows.

## Non-goals

- Staging is not an identity-profile/tag management system.
- The system does not keep full original-image copies in cache.
- The system does not delete a source file merely because a user dismisses a case.

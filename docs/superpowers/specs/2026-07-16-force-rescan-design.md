# Force Rescan Design

## Goal

Add a Force Rescan action to Identity Manager. It rescans selected folders even
when a path or file hash already exists, replaces the old recognition result for
each scanned file, and runs the normal file-organization workflow.

## User flow

Identity Manager shows a **Force Rescan** command beside its existing scan
action. The user selects a source folder, receives a destructive-action warning,
and confirms. The client sends `force_reprocess=true` through the existing
`IngestRequest` stream and displays normal scan progress.

## Replacement semantics

For every forced file, the service locates previous `Photo` records by current
path and hash. Before fresh ingestion it removes the old photo's faces,
embeddings, bodies, subcluster memberships, and unresolved staging items tied to
those faces. It then removes the old photo record. The new scan creates exactly
one replacement photo and uses the existing organization rules: move to the
lowest-ID recognized person, copy for other recognized people, or move to
`Unknown`; unmatched faces are grouped in Staging.

Existing people and their manual `custom_threshold` values are never deleted.

## Rebuild of recognition statistics

The service records every active or unidentified subcluster affected by removal.
After deleting old faces and again after adding replacement faces, it rebuilds
each affected subcluster from its remaining memberships:

- select up to eight valid face embeddings as exemplars;
- set `member_count` to the actual membership count;
- calculate pairwise cosine-distance `intra_mean` and `intra_std` from those
  exemplars;
- mark an empty subcluster inactive and clear its exemplar list.

Automatic-assignment thresholds are then derived from rebuilt stats: 0.32 for
fewer than five members; otherwise `clamp(intra_mean - 1.5 * intra_std, 0.20,
0.42)`. `dynamic_threshold` is read from the rebuilt primary subcluster;
`custom_threshold` remains unchanged. The face-recognition model itself is not
trained or modified; embeddings are regenerated using the configured model.

## Safety and audit

The backend emits a batch-tagged `photo_force_rescanned` audit event containing
the old and replacement photo IDs plus rebuilt subcluster IDs. A failed forced
ingestion leaves the old database record intact. Normal file-organization
rollback restores moved or copied files if its database transaction cannot
commit.

## Scope

The feature reuses the existing gRPC request field and Scan Activity mechanism.
It does not add model training, delete people, or introduce a new database
schema.

# Scan Organization Design

## Goal

After a folder scan, organize every processed file below the configured output directory, show the resulting destinations in Identity Manager, and never create a provisional person for an unmatched face.

## Classification rules

- A face assigned to an existing, confirmed person is a recognized face.
- A face that does not match an existing confirmed person is added to an unidentified Staging group. The scan must not create a `Person_<id>` record for it.
- A file with no recognized faces is moved to `output_dir/Unknown`.
- A file with one recognized person is moved to `output_dir/<person name>`.
- A file with multiple recognized people is moved to the first person folder in stable person-ID order and copied to every other recognized person folder.
- A file that has both recognized and unmatched faces is still organized into the recognized person folders; the unmatched faces are also added to their Staging groups.
- The output-directory root must not contain processed media files.

## Unidentified face groups

- Persist a subcluster without a person association for unmatched face embeddings.
- Match subsequent unmatched embeddings to an existing unidentified subcluster using the same distance and threshold policy used for face clustering.
- Expose each unidentified subcluster as one Staging item with a representative preview and member count.
- Resolving a group by creating a person assigns its complete membership to the new person and makes the group an active person subcluster.

## File operations and audit trail

- Use the existing organizer for moves, collision handling, database path updates, and audit events.
- Record every destination for multi-person files in the event log, including whether it was a move, copy, or Unknown placement.
- Preserve source files when a move or copy fails and report the error in scan progress.

## Identity Manager scan activity

- Add a Scan Activity panel to Identity Manager.
- On scan completion, load the event-log entries for the completed scan batch and display concise lines such as `A.jpg → Nhung`, `A.jpg → An (copy)`, and `B.jpg → Unknown (1 face awaiting review)`.
- Keep existing person-list refresh behavior after scan completion.

## Dashboard

- Remove the Dashboard scan button and its click handler.
- Folder Scanner remains the only UI that starts a scan.

## Verification

- Add backend coverage for recognized, multi-person, Unknown, mixed recognized/unmatched, and grouped-unidentified outcomes.
- Add frontend coverage for Identity Manager scan-activity rendering and removal of the Dashboard scan command.

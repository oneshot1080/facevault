"""Business event types required by the data-transparency contract."""

EVENT_TYPES = frozenset({
    "auto_assign_face",
    "new_subcluster_created",
    "face_low_quality_staged",
    "face_discarded_overlap",
    "face_discarded_detection",
    "subcluster_split_confirmed",
    "subcluster_merge_auto",
    "person_merge_confirmed",
    "person_merge_reverted",
    "user_correction",
    "face_deleted",
    "exemplar_replaced",
    "photo_marked_corrupt",
    "model_migration_started",
    "model_migration_completed",
    "bulk_import_clustered",
    "body_hint_created",
    "body_hint_accepted",
    "body_hint_rejected",
    "config_changed",
    "schema_migration",
    "service_start",
    "service_stop",
    # Existing ingestion and staging diagnostics remain auditable.
    "photo_ingested",
    "video_ingested",
    "face_unmatched_staged",
    "unidentified_group_created",
    "unidentified_group_extended",
    "photo_force_rescanned",
    "photo_location_created",
    "photo_location_removed",
    "person_directory_renamed",
    "staging_item_resolved",
    "staging_preview_generated",
    "staging_source_relinked",
    "staging_replacement_attached",
    "person_enrolled",
    "retroactive_scan_completed",
    "merge_suggestion_approved",
    "merge_suggestion_dismissed",
    "merge_suggestions_batch_approved",
})


def validate_event_type(event_type: str) -> None:
    if event_type not in EVENT_TYPES and not event_type.startswith("test_"):
        raise ValueError(f"Unsupported event type: {event_type}")

"""Safe schema migrations for the specification-compliant database."""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

from sqlalchemy import Engine, inspect, text

CURRENT_SCHEMA_VERSION = 4


def backup_database(path: Path) -> Path:
    """Create a timestamped backup next to an existing SQLite database."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)
    stamp = datetime.utcnow().strftime("%Y%m%d%H%M%S")
    backup = path.with_name(f"{path.name}.backup-{stamp}")
    shutil.copy2(path, backup)
    return backup


def apply_migrations(engine: Engine) -> None:
    """Apply idempotent migrations without deleting existing application data."""
    inspector = inspect(engine)
    if "schema_versions" not in inspector.get_table_names():
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS schema_versions "
                "(version INTEGER PRIMARY KEY, applied_at DATETIME NOT NULL)"
            ))

    with engine.begin() as conn:
        def add_missing_columns(table: str, columns: dict[str, str]) -> None:
            if table not in inspect(conn).get_table_names():
                return
            existing = {
                column["name"]
                for column in inspect(conn).get_columns(table)
            }
            for name, definition in columns.items():
                if name not in existing:
                    conn.execute(text(
                        f"ALTER TABLE {table} ADD COLUMN {name} {definition}"
                    ))

        add_missing_columns("photos", {
            "taken_at": "DATETIME",
            "width": "INTEGER",
            "height": "INTEGER",
            "import_batch_id": "TEXT",
        })
        add_missing_columns("event_log", {
            "batch_id": "TEXT",
        })
        add_missing_columns("embeddings", {
            "model_version_id": "INTEGER",
        })
        add_missing_columns("photo_identity_assignments", {
            "authority": "TEXT",
        })
        if "photo_identity_assignments" in inspect(conn).get_table_names():
            conn.execute(text(
                "UPDATE photo_identity_assignments SET authority = 'manual' WHERE authority IS NULL"
            ))

        applied = {
            row[0]
            for row in conn.execute(text("SELECT version FROM schema_versions"))
        }

        if 1 not in applied:
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS background_jobs ("
                "job_id VARCHAR PRIMARY KEY, job_type VARCHAR NOT NULL, "
                "status VARCHAR NOT NULL DEFAULT 'pending', progress FLOAT NOT NULL DEFAULT 0.0, "
                "payload_json TEXT NOT NULL DEFAULT '{}', error_message TEXT, request_id VARCHAR, "
                "created_at DATETIME NOT NULL, started_at DATETIME, completed_at DATETIME)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_background_jobs_status "
                "ON background_jobs(status)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_event_log_target "
                "ON event_log(target_type, target_id, ts)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_event_log_batch "
                "ON event_log(batch_id)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_staging_resolution "
                "ON staging_items(resolution, created_at)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_faces_model_version "
                "ON faces(model_version_id)"
            ))
            conn.execute(text(
                "INSERT INTO schema_versions(version, applied_at) VALUES (1, :ts)"
            ), {"ts": datetime.utcnow()})
            conn.execute(text(
                "INSERT INTO event_log(ts, event_type, actor, target_type, target_id, "
                "before_state, after_state, trigger_reason) "
                "VALUES (:ts, 'schema_migration', 'system', 'photo', 0, :before, :after, :reason)"
            ), {
                "ts": datetime.utcnow(),
                "before": "{}",
                "after": '{"schema_version": 1}',
                "reason": '{"algorithm":"versioned_migration","version":1}',
            })

        if 2 not in applied:
            add_missing_columns("staging_items", {
                "photo_id": "INTEGER",
                "representative_face_id": "INTEGER",
                "subcluster_id": "INTEGER",
                "preview_path": "TEXT",
                "source_state": "TEXT",
                "tags_json": "TEXT",
                "review_state": "TEXT",
            })
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS photo_identity_assignments ("
                "assignment_id INTEGER PRIMARY KEY, photo_id INTEGER NOT NULL, "
                "person_id INTEGER NOT NULL, evidence_type TEXT NOT NULL, body_id INTEGER, "
                "face_id INTEGER, assignment_method TEXT NOT NULL, authority TEXT)"
            ))
            add_missing_columns("photo_identity_assignments", {
                "authority": "TEXT",
            })
            conn.execute(text(
                "UPDATE photo_identity_assignments SET authority = 'manual' WHERE authority IS NULL"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_staging_unresolved_review "
                "ON staging_items(resolution, review_state, created_at)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_photo_identity_assignment_photo "
                "ON photo_identity_assignments(photo_id)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_photo_identity_assignment_person "
                "ON photo_identity_assignments(person_id)"
            ))
            conn.execute(text(
                "INSERT INTO schema_versions(version, applied_at) VALUES (2, :ts)"
            ), {"ts": datetime.utcnow()})

        if 3 not in applied:
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS photo_locations ("
                "location_id INTEGER PRIMARY KEY, photo_id INTEGER NOT NULL, path TEXT NOT NULL, "
                "role TEXT NOT NULL, person_id INTEGER, content_hash TEXT NOT NULL, "
                "created_at DATETIME NOT NULL, "
                "FOREIGN KEY(photo_id) REFERENCES photos(photo_id), "
                "FOREIGN KEY(person_id) REFERENCES persons(person_id))"
            ))
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_photo_locations_path "
                "ON photo_locations(path)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_photo_locations_photo "
                "ON photo_locations(photo_id)"
            ))
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_photo_locations_person "
                "ON photo_locations(photo_id, person_id)"
            ))
            conn.execute(text(
                "INSERT INTO schema_versions(version, applied_at) VALUES (3, :ts)"
            ), {"ts": datetime.utcnow()})
            conn.execute(text(
                "INSERT INTO event_log(ts, event_type, actor, target_type, target_id, "
                "before_state, after_state, trigger_reason) "
                "VALUES (:ts, 'schema_migration', 'system', 'photo', 0, :before, :after, :reason)"
            ), {
                "ts": datetime.utcnow(),
                "before": "{}",
                "after": '{"schema_version": 3}',
                "reason": '{"algorithm":"versioned_migration","version":3}',
            })

        if 4 not in applied:
            add_missing_columns("persons", {
                "embedding_centroids": "TEXT",
                "custom_threshold": "FLOAT",
                "dynamic_threshold": "FLOAT",
                "dynamic_cluster_thresholds": "TEXT",
                "average_similarity": "FLOAT",
            })
            person_columns = {
                column["name"]
                for column in inspect(conn).get_columns("persons")
            }
            person_identifier = next(
                (name for name in ("person_id", "id") if name in person_columns),
                None,
            )
            if person_identifier and "embedding_mean" in person_columns:
                rows = conn.execute(text(
                    f"SELECT {person_identifier}, embedding_mean FROM persons "
                    "WHERE embedding_mean IS NOT NULL AND embedding_centroids IS NULL"
                ))
                for person_id, embedding_mean in rows:
                    try:
                        mean = json.loads(embedding_mean)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(mean, list):
                        conn.execute(text(
                            f"UPDATE persons SET embedding_centroids = :centroids "
                            f"WHERE {person_identifier} = :person_id"
                        ), {
                            "centroids": json.dumps([mean]),
                            "person_id": person_id,
                        })

            add_missing_columns("person_samples", {
                "file_size": "INTEGER",
                "file_mtime": "FLOAT",
                "file_signature": "TEXT",
            })
            conn.execute(text(
                "INSERT INTO schema_versions(version, applied_at) VALUES (4, :ts)"
            ), {"ts": datetime.utcnow()})

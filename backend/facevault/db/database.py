"""Database initialisation and session factory."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Generator, TYPE_CHECKING

from contextlib import contextmanager
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from facevault.db.models import Base
if TYPE_CHECKING:
    from facevault.db.models import Photo

logger = logging.getLogger(__name__)

_APP_DIR = Path.home() / ".facevault"
_DB_PATH = _APP_DIR / "facevault.db"

_engine = None
_SessionFactory: sessionmaker | None = None


def init_db(db_path: Path | None = None) -> None:
    """Create engine and all tables."""
    global _engine, _SessionFactory

    path = db_path or _DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)

    _engine = create_engine(
        f"sqlite:///{path}",
        connect_args={"check_same_thread": False, "timeout": 30},
        echo=False,
    )

    # Enable WAL mode for better concurrency and load sqlite-vec extension
    @event.listens_for(_engine, "connect")
    def set_sqlite_pragma(dbapi_conn, _):
        try:
            import sqlite_vec
            dbapi_conn.enable_load_extension(True)
            sqlite_vec.load(dbapi_conn)
            dbapi_conn.enable_load_extension(False)
            logger.info("Loaded sqlite-vec extension successfully")
        except Exception as e:
            logger.warning("Could not load sqlite-vec extension: %s", e)
            
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    Base.metadata.create_all(_engine)

    from facevault.db.migrations import apply_migrations
    apply_migrations(_engine)

    # Normalize legacy staging rows only after the v2 schema is available.
    from facevault.config import Config
    from facevault.core.staging_case_migration import normalize_unresolved_staging_cases
    normalization_session = sessionmaker(bind=_engine, expire_on_commit=False)()
    try:
        config = Config(normalization_session)
        from facevault.core.filesystem_operation import FilesystemOperationJournal
        import json
        from facevault.db.models import EventLog
        committed_operation_ids = set()
        for log_event in normalization_session.query(EventLog).filter(EventLog.event_type.in_(["photo_organized", "photo_moved"])):
            try:
                state = json.loads(log_event.after_state or "{}")
                if state.get("operation_id"):
                    committed_operation_ids.add(state["operation_id"])
            except (TypeError, ValueError):
                continue
        FilesystemOperationJournal.reconcile_file(
            config.output_dir / ".facevault-allocation-journal.json",
            committed_operation_ids,
        )
        from facevault.core.location_migration import backfill_photo_locations
        from facevault.db.models import Photo, PhotoLocation
        has_unmigrated = (
            normalization_session.query(Photo.photo_id)
            .filter(~Photo.photo_id.in_(normalization_session.query(PhotoLocation.photo_id)))
            .first()
            is not None
        )
        if has_unmigrated:
            backfill_photo_locations(normalization_session, config.output_dir)
        normalize_unresolved_staging_cases(
            normalization_session,
            config.output_dir,
            config.staging_preview_dir,
        )
        normalization_session.commit()
    except Exception:
        normalization_session.rollback()
        logger.exception("Legacy staging normalization failed during database startup")
    finally:
        normalization_session.close()

    # Run automatic schema migration if persons table exists
    from sqlalchemy import inspect, text
    inspector = inspect(_engine)
    if "persons" in inspector.get_table_names():
        columns = [c["name"] for c in inspector.get_columns("persons")]
        with _engine.begin() as conn:
            if "embedding_centroids" not in columns:
                try:
                    conn.execute(text("ALTER TABLE persons ADD COLUMN embedding_centroids TEXT"))
                    logger.info("Database migration: Added embedding_centroids column to persons table")
                    
                    if "embedding_mean" in columns:
                        rows = conn.execute(text("SELECT id, embedding_mean FROM persons WHERE embedding_mean IS NOT NULL")).fetchall()
                        for row in rows:
                            person_id, old_mean_str = row
                            if old_mean_str:
                                try:
                                    import json
                                    old_mean = json.loads(old_mean_str)
                                    if isinstance(old_mean, list):
                                        new_centroids = [old_mean]
                                        new_centroids_str = json.dumps(new_centroids)
                                        conn.execute(
                                            text("UPDATE persons SET embedding_centroids = :centroids WHERE id = :id"),
                                            {"centroids": new_centroids_str, "id": person_id}
                                        )
                                except Exception as e:
                                    logger.error("Failed to migrate person %d old mean: %s", person_id, e)
                except Exception as e:
                    logger.error("Database migration for embedding_centroids failed: %s", e)
            
            # Migration for custom_threshold and dynamic_threshold
            if "custom_threshold" not in columns:
                try:
                    conn.execute(text("ALTER TABLE persons ADD COLUMN custom_threshold FLOAT"))
                    logger.info("Database migration: Added custom_threshold column to persons table")
                except Exception as e:
                    logger.error("Database migration for custom_threshold failed: %s", e)
            if "dynamic_threshold" not in columns:
                try:
                    conn.execute(text("ALTER TABLE persons ADD COLUMN dynamic_threshold FLOAT"))
                    logger.info("Database migration: Added dynamic_threshold column to persons table")
                except Exception as e:
                    logger.error("Database migration for dynamic_threshold failed: %s", e)
            if "dynamic_cluster_thresholds" not in columns:
                try:
                    conn.execute(text("ALTER TABLE persons ADD COLUMN dynamic_cluster_thresholds TEXT"))
                    logger.info("Database migration: Added dynamic_cluster_thresholds column to persons table")
                except Exception as e:
                    logger.error("Database migration for dynamic_cluster_thresholds failed: %s", e)
            if "average_similarity" not in columns:
                try:
                    conn.execute(text("ALTER TABLE persons ADD COLUMN average_similarity FLOAT"))
                    logger.info("Database migration: Added average_similarity column to persons table")
                except Exception as e:
                    logger.error("Database migration for average_similarity failed: %s", e)

    # Run self-healing schema migration for person_samples columns
    from sqlalchemy import inspect, text
    with _engine.begin() as conn:
        inspector = inspect(_engine)
        if "person_samples" in inspector.get_table_names():
            columns = [c["name"] for c in inspector.get_columns("person_samples")]
            if "file_size" not in columns:
                conn.execute(text("ALTER TABLE person_samples ADD COLUMN file_size INTEGER"))
            if "file_mtime" not in columns:
                conn.execute(text("ALTER TABLE person_samples ADD COLUMN file_mtime FLOAT"))
            if "file_signature" not in columns:
                conn.execute(text("ALTER TABLE person_samples ADD COLUMN file_signature TEXT"))

    _SessionFactory = sessionmaker(bind=_engine, expire_on_commit=False)
    logger.info(f"Database initialised at {path}")


def get_session() -> Session:
    """Return a new Session (caller must close)."""
    if _SessionFactory is None:
        init_db()
    return _SessionFactory()  # type: ignore[misc]


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """Context-manager style session with automatic commit/rollback."""
    session = get_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_photos_by_tag(session: Session, tag_name: str) -> list[Photo]:
    """Retrieve all Photos associated with a specific tag name."""
    from facevault.db.models import Photo, Tag, PhotoTag
    return (
        session.query(Photo)
        .join(PhotoTag, Photo.id == PhotoTag.photo_id)
        .join(Tag, PhotoTag.tag_id == Tag.id)
        .filter(Tag.name == tag_name)
        .all()
    )

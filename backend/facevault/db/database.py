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
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA cache_size=-64000")
        cursor.execute("PRAGMA temp_store=MEMORY")
        cursor.execute("PRAGMA mmap_size=268435456")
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
        from facevault.db.models import EventLog, Photo, PhotoLocation
        data_error_photo_ids = normalization_session.query(EventLog.target_id).filter(
            EventLog.event_type == "data_error",
            EventLog.target_type == "photo",
        )
        has_unmigrated = (
            normalization_session.query(Photo.photo_id)
            .filter(~Photo.photo_id.in_(normalization_session.query(PhotoLocation.photo_id)))
            .filter(~Photo.photo_id.in_(data_error_photo_ids))
            .first()
            is not None
        )
        if has_unmigrated:
            backfill_photo_locations(normalization_session, config.output_dir)
        from facevault.core.staging_case_migration import (
            normalize_unresolved_staging_cases,
            reconcile_unidentified_subclusters,
        )
        normalize_unresolved_staging_cases(
            normalization_session,
            config.output_dir,
            config.staging_preview_dir,
        )
        reconcile_unidentified_subclusters(normalization_session)
        normalization_session.commit()
    except Exception:
        normalization_session.rollback()
        logger.exception("Legacy staging normalization failed during database startup")
    finally:
        normalization_session.close()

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

from pathlib import Path

from sqlalchemy import create_engine, text

from facevault.db.database import init_db
from facevault.db.migrations import apply_migrations, backup_database
from facevault.db.models import EventLog, Photo, SchemaVersion


def test_migration_preserves_existing_rows(tmp_path: Path):
    db_path = tmp_path / "facevault.sqlite"
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE photos (photo_id INTEGER PRIMARY KEY, file_path TEXT NOT NULL, file_hash TEXT NOT NULL UNIQUE, imported_at DATETIME NOT NULL, status TEXT)"))
        conn.execute(text("CREATE TABLE event_log (event_id INTEGER PRIMARY KEY, ts DATETIME NOT NULL, event_type TEXT NOT NULL, actor TEXT, target_type TEXT NOT NULL, target_id INTEGER NOT NULL, before_state TEXT, after_state TEXT, trigger_reason TEXT NOT NULL, batch_id TEXT)"))
        conn.execute(text("INSERT INTO photos(photo_id, file_path, file_hash, imported_at, status) VALUES (1, 'a.jpg', 'hash-a', CURRENT_TIMESTAMP, 'active')"))

    init_db(db_path)

    from facevault.db.database import get_session
    session = get_session()
    try:
        assert session.query(Photo).count() == 1
        assert session.query(SchemaVersion).filter_by(version=1).count() == 1
        assert session.query(EventLog).filter_by(event_type="schema_migration").count() == 1
    finally:
        session.close()


def test_migration_is_idempotent(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'facevault.sqlite'}")
    from facevault.db.models import Base
    Base.metadata.create_all(engine)

    apply_migrations(engine)
    apply_migrations(engine)

    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM schema_versions WHERE version = 1")).scalar_one() == 1


def test_backup_database_copies_existing_file(tmp_path: Path):
    db_path = tmp_path / "facevault.sqlite"
    db_path.write_bytes(b"sqlite-fixture")

    backup = backup_database(db_path)

    assert backup.exists()
    assert backup.read_bytes() == db_path.read_bytes()

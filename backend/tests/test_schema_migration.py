import json
from pathlib import Path

from sqlalchemy import create_engine, inspect, text

from facevault.db.database import init_db
from facevault.db.migrations import apply_migrations, backup_database
from facevault.db.models import EventLog, Photo, SchemaVersion


def make_v2_database(tmp_path: Path, photo_path: str, file_hash: str):
    engine = create_engine(f"sqlite:///{tmp_path / 'facevault.sqlite'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE photos (photo_id INTEGER PRIMARY KEY, file_path TEXT NOT NULL, file_hash TEXT NOT NULL UNIQUE, imported_at DATETIME NOT NULL, taken_at DATETIME, width INTEGER, height INTEGER, import_batch_id TEXT, status TEXT)"))
        conn.execute(text("CREATE TABLE persons (person_id INTEGER PRIMARY KEY, display_name TEXT)"))
        conn.execute(text("CREATE TABLE event_log (event_id INTEGER PRIMARY KEY, ts DATETIME NOT NULL, event_type TEXT NOT NULL, actor TEXT, target_type TEXT NOT NULL, target_id INTEGER NOT NULL, before_state TEXT, after_state TEXT, trigger_reason TEXT NOT NULL, batch_id TEXT)"))
        conn.execute(text("CREATE TABLE embeddings (embedding_id INTEGER PRIMARY KEY, vector BLOB NOT NULL, dim INTEGER NOT NULL, model_version_id INTEGER)"))
        conn.execute(text("CREATE TABLE staging_items (staging_id INTEGER PRIMARY KEY, resolution TEXT, review_state TEXT, created_at DATETIME, photo_id INTEGER, representative_face_id INTEGER, subcluster_id INTEGER, preview_path TEXT, source_state TEXT, tags_json TEXT)"))
        conn.execute(text("CREATE TABLE schema_versions (version INTEGER PRIMARY KEY, applied_at DATETIME NOT NULL)"))
        conn.execute(text("INSERT INTO schema_versions(version, applied_at) VALUES (1, CURRENT_TIMESTAMP), (2, CURRENT_TIMESTAMP)"))
        conn.execute(text("INSERT INTO photos(photo_id, file_path, file_hash, imported_at, status) VALUES (1, :path, :hash, CURRENT_TIMESTAMP, 'active')"), {"path": photo_path, "hash": file_hash})
        conn.execute(text("INSERT INTO persons(person_id, display_name) VALUES (1, 'Legacy Person')"))
    return engine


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
        assert session.query(EventLog).filter_by(event_type="schema_migration").count() == 2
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


def test_schema_v3_adds_photo_locations_without_losing_photos(tmp_path: Path):
    engine = make_v2_database(tmp_path, photo_path="legacy.jpg", file_hash="hash-a")

    apply_migrations(engine)
    apply_migrations(engine)

    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM photos")).scalar_one() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM schema_versions WHERE version = 3")).scalar_one() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM event_log WHERE event_type = 'schema_migration' AND after_state = '{\"schema_version\": 3}'")).scalar_one() == 1
        assert "photo_locations" in inspect(conn).get_table_names()


def test_schema_v4_moves_legacy_person_columns_into_the_versioned_upgrade(tmp_path: Path):
    engine = make_v2_database(tmp_path, photo_path="legacy.jpg", file_hash="hash-a")
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE persons ADD COLUMN embedding_mean TEXT"))
        conn.execute(text("UPDATE persons SET embedding_mean = :mean WHERE person_id = 1"), {"mean": "[0.25, 0.75]"})

    apply_migrations(engine)
    apply_migrations(engine)

    with engine.connect() as conn:
        columns = {column["name"] for column in inspect(conn).get_columns("persons")}
        assert {
            "embedding_centroids",
            "custom_threshold",
            "dynamic_threshold",
            "dynamic_cluster_thresholds",
            "average_similarity",
        } <= columns
        assert conn.execute(text("SELECT COUNT(*) FROM schema_versions WHERE version = 4")).scalar_one() == 1
        assert json.loads(conn.execute(text("SELECT embedding_centroids FROM persons WHERE person_id = 1")).scalar_one()) == [[0.25, 0.75]]


def test_schema_v4_preserves_existing_embedding_centroids(tmp_path: Path):
    engine = make_v2_database(tmp_path, photo_path="legacy.jpg", file_hash="hash-a")
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE persons ADD COLUMN embedding_mean TEXT"))
        conn.execute(text("ALTER TABLE persons ADD COLUMN embedding_centroids TEXT"))
        conn.execute(text(
            "UPDATE persons SET embedding_mean = :mean, embedding_centroids = :centroids "
            "WHERE person_id = 1"
        ), {
            "mean": "[0.25, 0.75]",
            "centroids": "[[0.9, 0.1], [0.1, 0.9]]",
        })

    apply_migrations(engine)

    with engine.connect() as conn:
        assert json.loads(conn.execute(text(
            "SELECT embedding_centroids FROM persons WHERE person_id = 1"
        )).scalar_one()) == [[0.9, 0.1], [0.1, 0.9]]


def test_backup_database_copies_existing_file(tmp_path: Path):
    db_path = tmp_path / "facevault.sqlite"
    db_path.write_bytes(b"sqlite-fixture")

    backup = backup_database(db_path)

    assert backup.exists()
    assert backup.read_bytes() == db_path.read_bytes()

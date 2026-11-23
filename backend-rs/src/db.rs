use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use chrono::Utc;
use rusqlite::{params, Connection};

use crate::error::ApiResult;

#[allow(dead_code)]
pub const CURRENT_SCHEMA_VERSION: i64 = 4;

#[derive(Clone, Debug)]
pub struct Database {
    path: PathBuf,
}

impl Database {
    pub fn new(path: PathBuf) -> Self {
        Self { path }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn open(&self) -> ApiResult<Connection> {
        if let Some(parent) = self.path.parent() {
            fs::create_dir_all(parent)?;
        }
        let conn = Connection::open(&self.path)?;
        conn.busy_timeout(Duration::from_secs(30))?;
        conn.execute_batch(
            "
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            PRAGMA foreign_keys=ON;
            PRAGMA busy_timeout=30000;
            PRAGMA cache_size=-64000;
            PRAGMA temp_store=MEMORY;
            PRAGMA mmap_size=268435456;
            ",
        )?;
        Ok(conn)
    }

    pub fn init(&self) -> ApiResult<()> {
        let mut conn = self.open()?;
        create_base_tables(&conn)?;
        apply_migrations(&mut conn)?;
        Ok(())
    }
}

pub fn utc_now_str() -> String {
    Utc::now().format("%Y-%m-%d %H:%M:%S%.6f").to_string()
}

pub fn utc_now_iso() -> String {
    Utc::now().to_rfc3339()
}

fn create_base_tables(conn: &Connection) -> ApiResult<()> {
    conn.execute_batch(
        "
        CREATE TABLE IF NOT EXISTS photos (
            photo_id INTEGER PRIMARY KEY,
            file_path TEXT NOT NULL,
            file_hash TEXT NOT NULL UNIQUE,
            taken_at DATETIME,
            imported_at DATETIME NOT NULL,
            width INTEGER,
            height INTEGER,
            import_batch_id TEXT,
            status TEXT
        );

        CREATE TABLE IF NOT EXISTS persons (
            person_id INTEGER PRIMARY KEY,
            display_name TEXT,
            primary_subcluster_id INTEGER,
            created_at DATETIME,
            status TEXT,
            custom_threshold FLOAT,
            dynamic_threshold FLOAT,
            average_similarity FLOAT,
            embedding_centroids TEXT,
            dynamic_cluster_thresholds TEXT
        );

        CREATE TABLE IF NOT EXISTS photo_locations (
            location_id INTEGER PRIMARY KEY,
            photo_id INTEGER NOT NULL REFERENCES photos(photo_id),
            path TEXT NOT NULL,
            role TEXT NOT NULL,
            person_id INTEGER REFERENCES persons(person_id),
            content_hash TEXT NOT NULL,
            created_at DATETIME NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ux_photo_locations_path ON photo_locations(path);
        CREATE INDEX IF NOT EXISTS ix_photo_locations_photo ON photo_locations(photo_id);
        CREATE UNIQUE INDEX IF NOT EXISTS ux_photo_locations_person ON photo_locations(photo_id, person_id);

        CREATE TABLE IF NOT EXISTS model_versions (
            model_version_id INTEGER PRIMARY KEY,
            model_name TEXT,
            version_tag TEXT,
            dim INTEGER,
            activated_at DATETIME,
            deprecated_at DATETIME
        );

        CREATE TABLE IF NOT EXISTS embeddings (
            embedding_id INTEGER PRIMARY KEY,
            vector BLOB NOT NULL,
            dim INTEGER NOT NULL,
            model_version_id INTEGER REFERENCES model_versions(model_version_id)
        );

        CREATE TABLE IF NOT EXISTS faces (
            face_id INTEGER PRIMARY KEY,
            photo_id INTEGER REFERENCES photos(photo_id),
            bbox_x FLOAT,
            bbox_y FLOAT,
            bbox_w FLOAT,
            bbox_h FLOAT,
            detection_confidence FLOAT,
            quality_score FLOAT,
            pose_yaw FLOAT,
            pose_pitch FLOAT,
            embedding_id INTEGER REFERENCES embeddings(embedding_id),
            model_version_id INTEGER REFERENCES model_versions(model_version_id),
            created_at DATETIME
        );

        CREATE TABLE IF NOT EXISTS bodies (
            body_id INTEGER PRIMARY KEY,
            photo_id INTEGER REFERENCES photos(photo_id),
            bbox_x FLOAT,
            bbox_y FLOAT,
            bbox_w FLOAT,
            bbox_h FLOAT,
            detection_confidence FLOAT,
            linked_face_id INTEGER REFERENCES faces(face_id)
        );

        CREATE TABLE IF NOT EXISTS subclusters (
            subcluster_id INTEGER PRIMARY KEY,
            person_id INTEGER REFERENCES persons(person_id),
            exemplar_face_ids TEXT,
            centroid_vector BLOB,
            member_count INTEGER DEFAULT 0,
            intra_mean FLOAT,
            intra_std FLOAT,
            status TEXT,
            created_at DATETIME,
            updated_at DATETIME
        );

        CREATE TABLE IF NOT EXISTS subcluster_members (
            subcluster_id INTEGER NOT NULL REFERENCES subclusters(subcluster_id),
            face_id INTEGER NOT NULL REFERENCES faces(face_id),
            distance_to_nearest_exemplar FLOAT,
            assignment_method TEXT,
            assigned_at DATETIME,
            PRIMARY KEY (subcluster_id, face_id)
        );

        CREATE TABLE IF NOT EXISTS staging_items (
            staging_id INTEGER PRIMARY KEY,
            item_type TEXT,
            payload_json TEXT NOT NULL,
            created_at DATETIME,
            resolved_at DATETIME,
            resolution TEXT,
            photo_id INTEGER REFERENCES photos(photo_id),
            representative_face_id INTEGER REFERENCES faces(face_id),
            subcluster_id INTEGER REFERENCES subclusters(subcluster_id),
            preview_path TEXT,
            source_state TEXT,
            tags_json TEXT,
            review_state TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_staging_unresolved_review
            ON staging_items(resolution, review_state, created_at);

        CREATE TABLE IF NOT EXISTS photo_identity_assignments (
            assignment_id INTEGER PRIMARY KEY,
            photo_id INTEGER NOT NULL REFERENCES photos(photo_id),
            person_id INTEGER NOT NULL REFERENCES persons(person_id),
            evidence_type TEXT NOT NULL,
            body_id INTEGER REFERENCES bodies(body_id),
            face_id INTEGER REFERENCES faces(face_id),
            assignment_method TEXT NOT NULL,
            authority TEXT DEFAULT 'manual'
        );
        CREATE INDEX IF NOT EXISTS ix_photo_identity_assignment_photo ON photo_identity_assignments(photo_id);
        CREATE INDEX IF NOT EXISTS ix_photo_identity_assignment_person ON photo_identity_assignments(person_id);

        CREATE TABLE IF NOT EXISTS event_log (
            event_id INTEGER PRIMARY KEY,
            ts DATETIME NOT NULL,
            event_type TEXT NOT NULL,
            actor TEXT,
            target_type TEXT NOT NULL,
            target_id INTEGER NOT NULL,
            before_state TEXT,
            after_state TEXT,
            trigger_reason TEXT NOT NULL,
            batch_id TEXT
        );

        CREATE TABLE IF NOT EXISTS app_config (
            key VARCHAR PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS background_jobs (
            job_id VARCHAR PRIMARY KEY,
            job_type VARCHAR NOT NULL,
            status VARCHAR NOT NULL DEFAULT 'pending',
            progress FLOAT NOT NULL DEFAULT 0.0,
            payload_json TEXT NOT NULL DEFAULT '{}',
            error_message TEXT,
            request_id VARCHAR,
            created_at DATETIME NOT NULL,
            started_at DATETIME,
            completed_at DATETIME
        );

        CREATE TABLE IF NOT EXISTS schema_versions (
            version INTEGER PRIMARY KEY,
            applied_at DATETIME NOT NULL
        );
        ",
    )?;
    Ok(())
}

fn table_columns(conn: &Connection, table: &str) -> ApiResult<HashSet<String>> {
    let mut stmt = conn.prepare(&format!("PRAGMA table_info({table})"))?;
    let rows = stmt.query_map([], |r| r.get::<_, String>(1))?;
    let mut cols = HashSet::new();
    for c in rows {
        cols.insert(c?);
    }
    Ok(cols)
}

fn table_exists(conn: &Connection, table: &str) -> ApiResult<bool> {
    let count: i64 = conn.query_row(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?1",
        params![table],
        |r| r.get(0),
    )?;
    Ok(count > 0)
}

fn add_missing_columns(conn: &Connection, table: &str, defs: &[(&str, &str)]) -> ApiResult<()> {
    if !table_exists(conn, table)? {
        return Ok(());
    }
    let existing = table_columns(conn, table)?;
    for (name, def) in defs {
        if !existing.contains(*name) {
            conn.execute(&format!("ALTER TABLE {table} ADD COLUMN {name} {def}"), [])?;
        }
    }
    Ok(())
}

fn apply_migrations(conn: &mut Connection) -> ApiResult<()> {
    let tx = conn.transaction()?;

    add_missing_columns(
        &tx,
        "photos",
        &[
            ("taken_at", "DATETIME"),
            ("width", "INTEGER"),
            ("height", "INTEGER"),
            ("import_batch_id", "TEXT"),
        ],
    )?;
    add_missing_columns(&tx, "event_log", &[("batch_id", "TEXT")])?;
    add_missing_columns(&tx, "embeddings", &[("model_version_id", "INTEGER")])?;
    add_missing_columns(&tx, "photo_identity_assignments", &[("authority", "TEXT")])?;
    if table_exists(&tx, "photo_identity_assignments")? {
        tx.execute(
            "UPDATE photo_identity_assignments SET authority = 'manual' WHERE authority IS NULL",
            [],
        )?;
    }

    let mut applied = HashSet::new();
    {
        let mut stmt = tx.prepare("SELECT version FROM schema_versions")?;
        for row in stmt.query_map([], |r| r.get::<_, i64>(0))? {
            applied.insert(row?);
        }
    }

    let now = utc_now_str();

    if !applied.contains(&1) {
        tx.execute_batch(
            "
            CREATE INDEX IF NOT EXISTS ix_background_jobs_status ON background_jobs(status);
            CREATE INDEX IF NOT EXISTS ix_event_log_target ON event_log(target_type, target_id, ts);
            CREATE INDEX IF NOT EXISTS ix_event_log_batch ON event_log(batch_id);
            CREATE INDEX IF NOT EXISTS ix_staging_resolution ON staging_items(resolution, created_at);
            CREATE INDEX IF NOT EXISTS ix_faces_model_version ON faces(model_version_id);
            ",
        )?;
        tx.execute(
            "INSERT INTO schema_versions(version, applied_at) VALUES (1, ?1)",
            params![now],
        )?;
        tx.execute(
            "INSERT INTO event_log(ts, event_type, actor, target_type, target_id, before_state, after_state, trigger_reason)
             VALUES (?1, 'schema_migration', 'system', 'photo', 0, '{}', '{\"schema_version\": 1}', '{\"algorithm\":\"versioned_migration\",\"version\":1}')",
            params![now],
        )?;
    }

    if !applied.contains(&2) {
        add_missing_columns(
            &tx,
            "staging_items",
            &[
                ("photo_id", "INTEGER"),
                ("representative_face_id", "INTEGER"),
                ("subcluster_id", "INTEGER"),
                ("preview_path", "TEXT"),
                ("source_state", "TEXT"),
                ("tags_json", "TEXT"),
                ("review_state", "TEXT"),
            ],
        )?;
        tx.execute(
            "INSERT INTO schema_versions(version, applied_at) VALUES (2, ?1)",
            params![now],
        )?;
    }

    if !applied.contains(&3) {
        tx.execute(
            "INSERT INTO schema_versions(version, applied_at) VALUES (3, ?1)",
            params![now],
        )?;
        tx.execute(
            "INSERT INTO event_log(ts, event_type, actor, target_type, target_id, before_state, after_state, trigger_reason)
             VALUES (?1, 'schema_migration', 'system', 'photo', 0, '{}', '{\"schema_version\": 3}', '{\"algorithm\":\"versioned_migration\",\"version\":3}')",
            params![now],
        )?;
    }

    if !applied.contains(&4) {
        add_missing_columns(
            &tx,
            "persons",
            &[
                ("embedding_centroids", "TEXT"),
                ("custom_threshold", "FLOAT"),
                ("dynamic_threshold", "FLOAT"),
                ("dynamic_cluster_thresholds", "TEXT"),
                ("average_similarity", "FLOAT"),
            ],
        )?;
        tx.execute(
            "INSERT INTO schema_versions(version, applied_at) VALUES (4, ?1)",
            params![now],
        )?;
    }

    tx.commit()?;
    Ok(())
}

pub fn add_event_log(
    conn: &Connection,
    event_type: &str,
    actor: &str,
    target_type: &str,
    target_id: i64,
    trigger_reason: &serde_json::Value,
    before_state: Option<&serde_json::Value>,
    after_state: Option<&serde_json::Value>,
    batch_id: Option<&str>,
) -> ApiResult<i64> {
    let now = utc_now_str();
    let trigger_json = serde_json::to_string(trigger_reason)?;
    let before_json = before_state.map(serde_json::to_string).transpose()?;
    let after_json = after_state.map(serde_json::to_string).transpose()?;
    conn.execute(
        "INSERT INTO event_log (ts, event_type, actor, target_type, target_id, before_state, after_state, trigger_reason, batch_id)
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)",
        params![
            now,
            event_type,
            actor,
            target_type,
            target_id,
            before_json,
            after_json,
            trigger_json,
            batch_id
        ],
    )?;
    Ok(conn.last_insert_rowid())
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn db_init_is_idempotent_and_reaches_schema_v4() {
        let dir = tempdir().unwrap();
        let db = Database::new(dir.path().join("fv.db"));
        db.init().unwrap();
        db.init().unwrap();

        let conn = db.open().unwrap();
        let max_ver: i64 = conn
            .query_row("SELECT MAX(version) FROM schema_versions", [], |r| r.get(0))
            .unwrap();
        assert_eq!(max_ver, CURRENT_SCHEMA_VERSION);
    }
}

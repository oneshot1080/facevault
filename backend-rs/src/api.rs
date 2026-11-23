use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::Cursor;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant, UNIX_EPOCH};

use chrono::Utc;
use image::codecs::jpeg::JpegEncoder;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use walkdir::WalkDir;

use crate::config::{
    home_dir, is_any_video_path, is_image_path, is_supported_media_path, normalized_path,
    parse_scan_depth, validate_folder_sets, validate_setting, ConfigStore,
};
use crate::core_services::{
    assign_face_to_person_subclusters, assign_subcluster_faces_to_person, enroll_person_tx,
    get_or_create_model_version, ingest_file, load_active_subclusters_with_exemplars,
    run_refinement_job, run_retroactive_match, undo_batch as core_undo_batch,
    undo_event as core_undo_event, IngestDisposition,
};
use crate::db::{add_event_log, utc_now_str, Database};
use crate::engine::{
    decode_rgb_image, detect_linux_hardware_name, extract_video_frame_at, lock_unpoisoned,
    InferenceEngineCache, MODEL_VERSION_TAG,
};
use crate::error::{ApiError, ApiResult};
use crate::library_paths::{
    delete_person_directory, is_forbidden_path, managed_scan_exclusions, merge_person_directory,
    rename_person_directory, sha256_file, sync_output_library_persons,
    validate_person_directory_name,
};
use crate::math::{
    bytes_to_vec, calculate_quality_score, compute_accept_threshold, cosine_distance,
    effective_accept_threshold, l2_normalize, mean_normalized_vector, pairwise_stats, vec_to_bytes,
    DEFAULT_THRESHOLD,
};
use crate::organizer::StagingAllocationService;
use crate::staging_media::StagingMediaService;

const MAX_RETAINED_OPERATIONS: usize = 100;
const MAX_THUMB_CACHE_FILES: usize = 4_000;
const MAX_THUMB_CACHE_BYTES: u64 = 256 * 1024 * 1024;

pub struct BackendApi {
    db: Database,
    engine_cache: Arc<InferenceEngineCache>,
    operations: Arc<Mutex<HashMap<String, Value>>>,
    cancel_flags: Arc<Mutex<HashMap<String, Arc<AtomicBool>>>>,
    worker_handles: Arc<Mutex<Vec<JoinHandle<()>>>>,
    active_scan_id: Arc<Mutex<Option<String>>>,
    active_refinement_id: Arc<Mutex<Option<String>>>,
}

impl BackendApi {
    pub fn new(db: Database) -> Self {
        Self {
            db,
            engine_cache: Arc::new(InferenceEngineCache::new()),
            operations: Arc::new(Mutex::new(HashMap::new())),
            cancel_flags: Arc::new(Mutex::new(HashMap::new())),
            worker_handles: Arc::new(Mutex::new(Vec::new())),
            active_scan_id: Arc::new(Mutex::new(None)),
            active_refinement_id: Arc::new(Mutex::new(None)),
        }
    }

    #[allow(dead_code)]
    pub fn database(&self) -> &Database {
        &self.db
    }

    /// Reap finished background worker threads and bound retained completed operations
    /// so long-running sessions never leak threads or memory.
    fn reap_finished_work(&self) {
        {
            let mut handles = lock_unpoisoned(&self.worker_handles);
            let mut still_running = Vec::with_capacity(handles.len());
            for handle in handles.drain(..) {
                if handle.is_finished() {
                    let _ = handle.join();
                } else {
                    still_running.push(handle);
                }
            }
            *handles = still_running;
        }
        let mut ops = lock_unpoisoned(&self.operations);
        if ops.len() > MAX_RETAINED_OPERATIONS {
            let removable: Vec<String> = ops
                .iter()
                .filter_map(|(id, rec)| {
                    if rec.get("finished").and_then(|v| v.as_bool()) == Some(true) {
                        Some(id.clone())
                    } else {
                        None
                    }
                })
                .collect();
            let to_drop = ops.len().saturating_sub(MAX_RETAINED_OPERATIONS);
            let mut flags = lock_unpoisoned(&self.cancel_flags);
            for id in removable.into_iter().take(to_drop) {
                ops.remove(&id);
                flags.remove(&id);
            }
        }
    }

    fn update_operation(ops: &Mutex<HashMap<String, Value>>, op_id: &str, updates: Value) {
        let mut map = lock_unpoisoned(ops);
        if let Some(Value::Object(rec)) = map.get_mut(op_id) {
            if let Value::Object(patch) = updates {
                for (k, v) in patch {
                    rec.insert(k, v);
                }
            }
        }
    }

    pub fn get_config(&self) -> ApiResult<Value> {
        let conn = self.db.open()?;
        let cfg = ConfigStore::new(&conn);
        let mut settings = Map::new();
        for key in ["output_dir", "threshold_preset", "gpu_backend", "scan_depth"] {
            if let Some(val) = cfg.get(key) {
                if !val.is_empty() {
                    settings.insert(key.to_string(), Value::String(val));
                }
            }
        }
        Ok(json!({ "settings": Value::Object(settings) }))
    }

    pub fn update_config(&self, settings: HashMap<String, String>) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;
        let cfg = ConfigStore::new(&tx);

        let mut validated = HashMap::new();
        for (k, v) in &settings {
            validated.insert(k.clone(), validate_setting(k, v)?);
        }

        let watched_str = validated
            .get("watched_folders")
            .cloned()
            .or_else(|| cfg.get("watched_folders"))
            .unwrap_or_default();
        let excluded_str = validated
            .get("exclude_folders")
            .cloned()
            .or_else(|| cfg.get("exclude_folders"))
            .unwrap_or_default();
        let output_str = validated
            .get("output_dir")
            .cloned()
            .or_else(|| cfg.get("output_dir"))
            .unwrap_or_default();

        let watched: Vec<String> = watched_str.split(',').map(String::from).collect();
        let excluded: Vec<String> = excluded_str.split(',').map(String::from).collect();
        validate_folder_sets(&watched, &excluded, Some(&output_str))?;

        let mut before = Map::new();
        let mut after = Map::new();
        let mut keys: Vec<String> = validated.keys().cloned().collect();
        keys.sort();
        for k in &keys {
            before.insert(
                k.clone(),
                cfg.get(k).map(Value::String).unwrap_or(Value::Null),
            );
        }
        for (k, v) in &validated {
            cfg.set(k, v)?;
        }
        for k in &keys {
            after.insert(k.clone(), Value::String(cfg.get(k).unwrap_or_default()));
        }

        add_event_log(
            &tx,
            "config_changed",
            "user",
            "config",
            0,
            &json!({ "reason": "user_config_update", "keys": keys }),
            Some(&Value::Object(before)),
            Some(&Value::Object(after.clone())),
            None,
        )?;
        tx.commit()?;

        if validated.contains_key("gpu_backend") || validated.contains_key("gpu_device_id") {
            self.engine_cache.invalidate();
        }
        Ok(json!({ "settings": Value::Object(after) }))
    }

    pub fn get_dashboard(&self) -> ApiResult<Value> {
        let conn = self.db.open()?;
        let total_photos: i64 = conn.query_row("SELECT COUNT(*) FROM photos", [], |r| r.get(0))?;
        let active_persons: i64 = conn.query_row(
            "SELECT COUNT(*) FROM persons
             WHERE COALESCE(status, '') != 'deleted'
               AND COALESCE(display_name, '') NOT IN ('DoNot_Scan', 'Others', 'donot_scan', 'others')",
            [],
            |r| r.get(0),
        )?;
        let corrupt_photos: i64 = conn.query_row(
            "SELECT COUNT(*) FROM photos WHERE status = 'corrupt'",
            [],
            |r| r.get(0),
        )?;
        let staging_count: i64 = conn.query_row(
            "SELECT COUNT(*) FROM staging_items WHERE resolution IS NULL",
            [],
            |r| r.get(0),
        )?;

        let today_start = Utc::now().format("%Y-%m-%d 00:00:00").to_string();
        let moved_today: i64 = conn.query_row(
            "SELECT COUNT(*) FROM event_log
             WHERE ts >= ?1 AND event_type IN ('photo_moved', 'photo_organized')",
            params![today_start],
            |r| r.get(0),
        )?;

        let mut recent = Vec::new();
        {
            let mut stmt = conn.prepare(
                "SELECT ts, event_type, COALESCE(actor, '') FROM event_log ORDER BY ts DESC, event_id DESC LIMIT 10",
            )?;
            let rows = stmt.query_map([], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                ))
            })?;
            for row in rows.flatten() {
                let hhmm = format_hhmm(&row.0);
                recent.push(format!("[{hhmm}] {}: {}", row.1, row.2));
            }
        }

        let db_size_str = match fs::metadata(self.db.path()) {
            Ok(meta) => format!("{:.2} MB", meta.len() as f64 / (1024.0 * 1024.0)),
            Err(_) => "0 MB".to_string(),
        };

        Ok(json!({
            "totalPhotos": total_photos,
            "activePersons": active_persons,
            "stagingItemsCount": staging_count,
            "corruptPhotos": corrupt_photos,
            "dbSizeBytes": db_size_str,
            "recentLogsSummary": recent,
            "movedToday": moved_today,
        }))
    }

    pub fn get_folders(&self) -> ApiResult<Value> {
        let conn = self.db.open()?;
        let cfg = ConfigStore::new(&conn);
        let watched: Vec<String> = cfg
            .get("watched_folders")
            .unwrap_or_default()
            .split(',')
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect();
        let excluded: Vec<String> = cfg
            .get("exclude_folders")
            .unwrap_or_default()
            .split(',')
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect();
        Ok(json!({
            "watchedFolders": watched,
            "excludeFolders": excluded,
        }))
    }

    pub fn update_folders(
        &self,
        watched_folders: Vec<String>,
        exclude_folders: Vec<String>,
    ) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;
        let cfg = ConfigStore::new(&tx);
        let output_dir = cfg.output_dir().to_string_lossy().into_owned();
        validate_folder_sets(&watched_folders, &exclude_folders, Some(&output_dir))?;
        let watched_val = validate_setting("watched_folders", &watched_folders.join(","))?;
        let excluded_val = validate_setting("exclude_folders", &exclude_folders.join(","))?;
        cfg.set("watched_folders", &watched_val)?;
        cfg.set("exclude_folders", &excluded_val)?;
        tx.commit()?;
        Ok(json!({
            "success": true,
            "message": "Folders updated successfully.",
        }))
    }

    pub fn get_persons(&self) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let output_dir = ConfigStore::new(&conn).output_dir();
        if let Err(err) = sync_output_library_persons(&mut conn, &output_dir) {
            crate::logging::log_error(&format!("sync_output_library_persons failed: {err}"));
        }

        let persons: Vec<(
            i64,
            String,
            Option<i64>,
            Option<f64>,
            Option<f64>,
            Option<f64>,
            Option<String>,
        )> = {
            let mut stmt = conn.prepare(
                "SELECT person_id, COALESCE(display_name, ''), primary_subcluster_id,
                        average_similarity, custom_threshold, dynamic_threshold, dynamic_cluster_thresholds
                 FROM persons
                 WHERE status = 'active'
                   AND COALESCE(display_name, '') NOT IN ('DoNot_Scan', 'Others', 'donot_scan', 'others')
                 ORDER BY person_id",
            )?;
            stmt.query_map([], |r| {
                Ok((
                    r.get(0)?,
                    r.get(1)?,
                    r.get(2)?,
                    r.get(3)?,
                    r.get(4)?,
                    r.get(5)?,
                    r.get(6)?,
                ))
            })?
            .filter_map(Result::ok)
            .collect()
        };

        // Batch-load active subclusters per person (1 query instead of N)
        let mut subs_by_person: HashMap<i64, Vec<(i64, i64, f64, f64)>> = HashMap::new();
        {
            let mut stmt = conn.prepare(
                "SELECT person_id, subcluster_id, COALESCE(member_count, 0),
                        COALESCE(intra_mean, 0.0), COALESCE(intra_std, 0.0)
                 FROM subclusters
                 WHERE status = 'active' AND person_id IS NOT NULL
                 ORDER BY subcluster_id",
            )?;
            for row in stmt
                .query_map([], |r| {
                    Ok((
                        r.get::<_, i64>(0)?,
                        r.get::<_, i64>(1)?,
                        r.get::<_, i64>(2)?,
                        r.get::<_, f64>(3)?,
                        r.get::<_, f64>(4)?,
                    ))
                })?
                .flatten()
            {
                subs_by_person
                    .entry(row.0)
                    .or_default()
                    .push((row.1, row.2, row.3, row.4));
            }
        }

        // Batch-load faces + photos joined across all active subclusters (1 query instead of N*M)
        type JoinedFace = (i64, i64, i64, Option<f64>, Option<f64>, Option<f64>, Option<f64>, String);
        let mut faces_by_person: HashMap<i64, Vec<JoinedFace>> = HashMap::new();
        {
            let mut stmt = conn.prepare(
                "SELECT s.person_id, f.face_id, f.photo_id,
                        f.bbox_x, f.bbox_y, f.bbox_w, f.bbox_h,
                        COALESCE(ph.file_path, '')
                 FROM subclusters s
                 JOIN subcluster_members sm ON sm.subcluster_id = s.subcluster_id
                 JOIN faces f ON f.face_id = sm.face_id
                 LEFT JOIN photos ph ON ph.photo_id = f.photo_id
                 WHERE s.status = 'active' AND s.person_id IS NOT NULL",
            )?;
            for row in stmt
                .query_map([], |r| {
                    Ok((
                        r.get::<_, i64>(0)?,
                        r.get::<_, i64>(1)?,
                        r.get::<_, Option<i64>>(2)?.unwrap_or(0),
                        r.get::<_, Option<f64>>(3)?,
                        r.get::<_, Option<f64>>(4)?,
                        r.get::<_, Option<f64>>(5)?,
                        r.get::<_, Option<f64>>(6)?,
                        r.get::<_, String>(7)?,
                    ))
                })?
                .flatten()
            {
                faces_by_person.entry(row.0).or_default().push(row);
            }
        }

        // Batch-load photo_locations per person so folder-imported photos appear in photoPaths too
        let mut locs_by_person: HashMap<i64, Vec<(i64, String)>> = HashMap::new();
        {
            let mut stmt = conn.prepare(
                "SELECT person_id, photo_id, path
                 FROM photo_locations
                 WHERE person_id IS NOT NULL",
            )?;
            for row in stmt
                .query_map([], |r| {
                    Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?, r.get::<_, String>(2)?))
                })?
                .flatten()
            {
                locs_by_person
                    .entry(row.0)
                    .or_default()
                    .push((row.1, row.2));
            }
        }

        let mut items = Vec::with_capacity(persons.len());
        for (pid, name, primary_sub_id, avg_sim, custom_th, dyn_th, cluster_th_json) in persons {
            let subclusters = subs_by_person.get(&pid).map(Vec::as_slice).unwrap_or(&[]);
            let joined = faces_by_person.get(&pid).map(Vec::as_slice).unwrap_or(&[]);
            let sample_count = joined.len();

            let mut photo_map: HashMap<i64, String> = HashMap::new();
            let mut faces_out = Vec::with_capacity(joined.len());

            for &(_, fid, ph_id, bx, by, bw, bh, ref raw_fp) in joined {
                if ph_id <= 0 {
                    continue;
                }
                let resolved_fp = photo_map
                    .entry(ph_id)
                    .or_insert_with(|| {
                        if !raw_fp.is_empty() && Path::new(raw_fp).is_file() {
                            return raw_fp.clone();
                        }
                        if let Ok(mut stmt) =
                            conn.prepare("SELECT path FROM photo_locations WHERE photo_id = ?1")
                        {
                            if let Ok(rows) = stmt.query_map(params![ph_id], |r| r.get::<_, String>(0))
                            {
                                for loc in rows.flatten() {
                                    if !loc.is_empty() && Path::new(&loc).is_file() {
                                        let _ = conn.execute(
                                            "UPDATE photos SET file_path = ?1 WHERE photo_id = ?2",
                                            params![loc, ph_id],
                                        );
                                        return loc;
                                    }
                                }
                            }
                        }
                        raw_fp.clone()
                    })
                    .clone();
                if !resolved_fp.is_empty() {
                    faces_out.push(json!({
                        "faceId": fid,
                        "photoPath": resolved_fp,
                        "bboxX": bx.unwrap_or(0.0),
                        "bboxY": by.unwrap_or(0.0),
                        "bboxW": bw.unwrap_or(0.0),
                        "bboxH": bh.unwrap_or(0.0),
                    }));
                }
            }

            for &(ph_id, ref loc_path) in locs_by_person.get(&pid).map(Vec::as_slice).unwrap_or(&[]) {
                if !photo_map.contains_key(&ph_id)
                    && !loc_path.is_empty()
                    && Path::new(loc_path).is_file()
                {
                    photo_map.insert(ph_id, loc_path.clone());
                }
            }

            let mut photo_paths: Vec<String> = photo_map.into_values().collect();
            photo_paths.sort_by_key(|p| path_sort_key(p));

            let mut dynamic_threshold = dyn_th.unwrap_or(0.0) as f32;
            if dynamic_threshold <= 0.0 {
                let target_sub = primary_sub_id
                    .and_then(|psid| subclusters.iter().find(|s| s.0 == psid))
                    .or_else(|| subclusters.first());
                if let Some((_, mcount, imean, istd)) = target_sub {
                    dynamic_threshold = compute_accept_threshold(
                        (*mcount).max(0) as usize,
                        *imean as f32,
                        *istd as f32,
                        1.5,
                    );
                }
                if dynamic_threshold <= 0.0 {
                    dynamic_threshold = DEFAULT_THRESHOLD;
                }
            }

            items.push(json!({
                "id": pid,
                "name": name,
                "sampleCount": sample_count,
                "averageSimilarity": avg_sim.unwrap_or(0.0),
                "customThreshold": custom_th.unwrap_or(-1.0),
                "dynamicThreshold": dynamic_threshold,
                "clusterThresholdsJson": cluster_th_json.unwrap_or_default(),
                "photoPaths": photo_paths,
                "faces": faces_out,
            }));
        }

        Ok(json!({ "items": items }))
    }

    /// Sync sorted folders in `output_dir` into the DB and extract up to `max_samples_per_person`
    /// face embeddings for any person who does not yet have an active face subcluster.
    pub fn sync_library_embeddings(&self, max_samples_per_person: usize) -> ApiResult<Value> {
        let max_samples = max_samples_per_person.clamp(1, 32);
        let mut conn = self.db.open()?;
        let (output_dir, backend, device_id) = {
            let cfg = ConfigStore::new(&conn);
            (cfg.output_dir(), cfg.gpu_backend(), cfg.gpu_device_id())
        };
        let linked_files = sync_output_library_persons(&mut conn, &output_dir)?;

        // Find active persons that have 0 active subclusters with centroid/exemplars
        let targets: Vec<(i64, String)> = {
            let mut stmt = conn.prepare(
                "SELECT p.person_id, COALESCE(p.display_name, '')
                 FROM persons p
                 WHERE p.status = 'active'
                   AND NOT EXISTS (
                       SELECT 1 FROM subclusters s
                       WHERE s.person_id = p.person_id
                         AND s.status = 'active'
                         AND COALESCE(s.member_count, 0) > 0
                   )
                 ORDER BY p.person_id",
            )?;
            stmt.query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)))?
                .filter_map(Result::ok)
                .collect()
        };

        if targets.is_empty() {
            let total_persons: i64 = conn.query_row(
                "SELECT COUNT(*) FROM persons WHERE status = 'active'",
                [],
                |r| r.get(0),
            )?;
            return Ok(json!({
                "success": true,
                "linkedFiles": linked_files,
                "personsTrained": 0,
                "samplesEnrolled": 0,
                "totalPersons": total_persons,
                "message": "All persons in output directory are already synced and trained.",
            }));
        }

        let engines = self.engine_cache.get(&backend, device_id)?;
        let mv = get_or_create_model_version(&conn, 512, MODEL_VERSION_TAG)?;
        let mut persons_trained = 0usize;
        let mut samples_enrolled = 0usize;

        for (pid, pname) in targets {
            let candidate_paths: Vec<(i64, String)> = {
                let mut stmt = conn.prepare(
                    "SELECT pl.photo_id, pl.path
                     FROM photo_locations pl
                     WHERE pl.person_id = ?1
                     ORDER BY pl.location_id ASC",
                )?;
                stmt.query_map(params![pid], |r| {
                    Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?))
                })?
                .filter_map(Result::ok)
                .filter(|(_, p)| is_image_path(Path::new(p)) && Path::new(p).is_file())
                .collect()
            };
            if candidate_paths.is_empty() {
                continue;
            }

            let mut enrolled_faces: Vec<(i64, Vec<f32>)> = Vec::new();
            let scan_limit = (max_samples * 3).min(candidate_paths.len());

            for (photo_id, img_path) in candidate_paths.into_iter().take(scan_limit) {
                if enrolled_faces.len() >= max_samples {
                    break;
                }
                let Some(rgb) = decode_rgb_image(Path::new(&img_path)) else {
                    continue;
                };
                let det = {
                    let mut pair = lock_unpoisoned(&engines);
                    pair.face.detect_faces(&rgb)
                };
                let Ok(faces) = det else {
                    continue;
                };
                // Prefer solo-face photos so group photos never pollute another person's centroid;
                // only fall back to primary face when the person has <= 2 photos total.
                let chosen = if faces.len() == 1 {
                    faces.into_iter().next()
                } else if faces.len() > 1 && scan_limit <= 2 {
                    faces.into_iter().max_by(|a, b| {
                        a.det_score
                            .partial_cmp(&b.det_score)
                            .unwrap_or(std::cmp::Ordering::Equal)
                    })
                } else {
                    None
                };
                let Some(face) = chosen else {
                    continue;
                };
                let Some(emb) = face.embedding else {
                    continue;
                };
                let norm = l2_normalize(&emb);
                if norm.is_empty() {
                    continue;
                }

                let quality = calculate_quality_score(&rgb, face.bbox, face.pose);
                let (pose_pitch, pose_yaw) = face.pose.unwrap_or((0.0, 0.0));
                let now = utc_now_str();
                conn.execute(
                    "INSERT INTO embeddings (vector, dim, model_version_id) VALUES (?1, ?2, ?3)",
                    params![vec_to_bytes(&norm), norm.len() as i64, mv],
                )?;
                let eid = conn.last_insert_rowid();
                conn.execute(
                    "INSERT INTO faces (photo_id, bbox_x, bbox_y, bbox_w, bbox_h, detection_confidence, quality_score, pose_yaw, pose_pitch, embedding_id, model_version_id, created_at)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)",
                    params![
                        photo_id,
                        face.bbox[0] as f64,
                        face.bbox[1] as f64,
                        (face.bbox[2] - face.bbox[0]).max(0.0) as f64,
                        (face.bbox[3] - face.bbox[1]).max(0.0) as f64,
                        face.det_score as f64,
                        quality as f64,
                        pose_yaw as f64,
                        pose_pitch as f64,
                        eid,
                        mv,
                        now,
                    ],
                )?;
                let fid = conn.last_insert_rowid();
                enrolled_faces.push((fid, norm));
            }

            if enrolled_faces.is_empty() {
                continue;
            }

            let now = utc_now_str();
            let fids: Vec<i64> = enrolled_faces.iter().map(|(id, _)| *id).collect();
            let vecs: Vec<Vec<f32>> = enrolled_faces.iter().map(|(_, v)| v.clone()).collect();
            let (imean, istd) = pairwise_stats(&vecs);
            let centroid = mean_normalized_vector(&vecs)
                .map(|v| vec_to_bytes(&v))
                .unwrap_or_default();
            let ex_json = serde_json::to_string(&fids)?;
            let tx = conn.transaction()?;
            tx.execute(
                "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, intra_mean, intra_std, status, created_at, updated_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, 'active', ?7, ?7)",
                params![pid, ex_json, centroid, fids.len() as i64, imean as f64, istd as f64, now],
            )?;
            let sub_id = tx.last_insert_rowid();
            for &fid in &fids {
                tx.execute(
                    "INSERT OR IGNORE INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
                     VALUES (?1, ?2, 0.0, 'manual', ?3)",
                    params![sub_id, fid, now],
                )?;
            }
            let dyn_th = compute_accept_threshold(fids.len(), imean, istd, 1.5);
            let avg_sim = (1.0 - imean).clamp(0.0, 1.0);
            tx.execute(
                "UPDATE persons SET primary_subcluster_id = ?1, dynamic_threshold = ?2, average_similarity = ?3 WHERE person_id = ?4",
                params![sub_id, dyn_th as f64, avg_sim as f64, pid],
            )?;
            add_event_log(
                &tx,
                "person_library_trained",
                "system",
                "person",
                pid,
                &json!({ "display_name": pname, "samples": fids.len() }),
                None,
                Some(&json!({ "subcluster_id": sub_id, "samples": fids.len() })),
                None,
            )?;
            tx.commit()?;
            persons_trained += 1;
            samples_enrolled += fids.len();
        }

        let total_persons: i64 = conn.query_row(
            "SELECT COUNT(*) FROM persons WHERE status = 'active'",
            [],
            |r| r.get(0),
        )?;
        Ok(json!({
            "success": true,
            "linkedFiles": linked_files,
            "personsTrained": persons_trained,
            "samplesEnrolled": samples_enrolled,
            "totalPersons": total_persons,
            "message": format!("Synced {total_persons} person(s); trained {persons_trained} identity(ies) with {samples_enrolled} face sample(s)."),
        }))
    }

    pub fn create_person(&self, name: &str, sample_path: &str) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let mut copied_sample: Option<PathBuf> = None;

        let res: ApiResult<i64> = (|| {
            let tx = conn.transaction()?;
            let existing = active_person_names(&tx, None)?;
            let valid_name = validate_person_directory_name(Some(name), &existing)?;
            let now = utc_now_str();

            tx.execute(
                "INSERT INTO persons (display_name, status, created_at) VALUES (?1, 'active', ?2)",
                params![valid_name, now],
            )?;
            let person_id = tx.last_insert_rowid();

            let mut after_state = json!({
                "person_id": person_id,
                "display_name": valid_name,
                "status": "active",
            });

            if !sample_path.is_empty() {
                let src = Path::new(sample_path);
                if !src.is_file() {
                    return Err(ApiError::Validation(
                        "Sample path does not exist".to_string(),
                    ));
                }
                let dest_dir = home_dir().join(".facevault/samples").join(person_id.to_string());
                fs::create_dir_all(&dest_dir)?;
                let dest = dest_dir.join(src.file_name().unwrap_or_default());
                fs::copy(src, &dest)?;
                copied_sample = Some(dest.clone());
                if let Some(obj) = after_state.as_object_mut() {
                    obj.insert(
                        "sample_copied".to_string(),
                        Value::String(dest.to_string_lossy().into_owned()),
                    );
                }

                let cfg = ConfigStore::new(&tx);
                let engines = self
                    .engine_cache
                    .get(&cfg.gpu_backend(), cfg.gpu_device_id())?;
                let analyzed = {
                    let mut pair = lock_unpoisoned(&engines);
                    pair.face.analyze_image_primary(&dest)?
                };

                if let Some(primary) = analyzed {
                    if let Some(vec) = primary.embedding {
                        let mv = get_or_create_model_version(&tx, 512, MODEL_VERSION_TAG)?;
                        let fhash = sha256_file(&dest)?;
                        let photo_id: i64 = if let Some(existing_pid) = tx
                            .query_row(
                                "SELECT photo_id FROM photos WHERE file_hash = ?1",
                                params![fhash],
                                |r| r.get(0),
                            )
                            .optional()?
                        {
                            existing_pid
                        } else {
                            tx.execute(
                                "INSERT INTO photos (file_path, file_hash, imported_at, status) VALUES (?1, ?2, ?3, 'active')",
                                params![dest.to_string_lossy().as_ref(), fhash, now],
                            )?;
                            tx.last_insert_rowid()
                        };
                        let vec_bytes = vec_to_bytes(&vec);
                        tx.execute(
                            "INSERT INTO embeddings (vector, dim, model_version_id) VALUES (?1, 512, ?2)",
                            params![vec_bytes, mv],
                        )?;
                        let emb_id = tx.last_insert_rowid();
                        tx.execute(
                            "INSERT INTO faces (photo_id, bbox_x, bbox_y, bbox_w, bbox_h, detection_confidence, quality_score, pose_yaw, pose_pitch, embedding_id, model_version_id, created_at)
                             VALUES (?1, ?2, ?3, ?4, ?5, ?6, 1.0, 0.0, 0.0, ?7, ?8, ?9)",
                            params![
                                photo_id,
                                primary.bbox[0] as f64,
                                primary.bbox[1] as f64,
                                (primary.bbox[2] - primary.bbox[0]) as f64,
                                (primary.bbox[3] - primary.bbox[1]) as f64,
                                primary.det_score as f64,
                                emb_id,
                                mv,
                                now
                            ],
                        )?;
                        let face_id = tx.last_insert_rowid();
                        tx.execute(
                            "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, intra_mean, intra_std, status, created_at, updated_at)
                             VALUES (?1, ?2, ?3, 1, 0.0, 0.0, 'active', ?4, ?4)",
                            params![person_id, serde_json::to_string(&vec![face_id])?, vec_bytes, now],
                        )?;
                        let sub_id = tx.last_insert_rowid();
                        tx.execute(
                            "UPDATE persons SET primary_subcluster_id = ?1 WHERE person_id = ?2",
                            params![sub_id, person_id],
                        )?;
                        tx.execute(
                            "INSERT INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
                             VALUES (?1, ?2, 0.0, 'manual', ?3)",
                            params![sub_id, face_id, now],
                        )?;
                        if let Some(obj) = after_state.as_object_mut() {
                            obj.insert("primary_subcluster_id".to_string(), json!(sub_id));
                        }
                    }
                }
            }

            add_event_log(
                &tx,
                if sample_path.is_empty() {
                    "auto_assign_face"
                } else {
                    "new_subcluster_created"
                },
                "user",
                "person",
                person_id,
                &json!({ "action": "create_person", "name": valid_name }),
                None,
                Some(&after_state),
                None,
            )?;
            tx.commit()?;
            Ok(person_id)
        })();

        match res {
            Ok(pid) => Ok(json!({
                "success": true,
                "message": format!("Created person {pid}"),
            })),
            Err(err) => {
                cleanup_copied_sample(copied_sample.as_deref());
                Err(err)
            }
        }
    }

    pub fn update_person(
        &self,
        person_id: i64,
        name: Option<String>,
        custom_threshold: Option<f64>,
    ) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;

        let row: Option<(String, Option<f64>)> = tx
            .query_row(
                "SELECT COALESCE(display_name, ''), custom_threshold FROM persons WHERE person_id = ?1",
                params![person_id],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()?;
        let Some((current_name, before_threshold)) = row else {
            return Err(ApiError::NotFound("Person not found".to_string()));
        };

        if let Some(ref new_name) = name {
            let existing = active_person_names(&tx, Some(person_id))?;
            validate_person_directory_name(Some(new_name), &existing)?;
        }

        if let Some(th) = custom_threshold {
            let new_th = if th < 0.0 { None } else { Some(th) };
            tx.execute(
                "UPDATE persons SET custom_threshold = ?1 WHERE person_id = ?2",
                params![new_th, person_id],
            )?;
            add_event_log(
                &tx,
                "user_correction",
                "user",
                "person",
                person_id,
                &json!({ "reason": "person_threshold_update", "old": before_threshold, "new": new_th }),
                Some(&json!({ "custom_threshold": before_threshold })),
                Some(&json!({ "custom_threshold": new_th })),
                None,
            )?;
        }

        let mut renamed_dirs: Option<(PathBuf, PathBuf)> = None;
        if let Some(new_name) = name {
            if new_name != current_name {
                let output_dir = ConfigStore::new(&tx).output_dir();
                let old_dir = normalized_path(&output_dir).join(current_name.trim());
                let new_dir = rename_person_directory(&tx, person_id, Some(&current_name), &new_name, &output_dir)?;
                if !current_name.trim().is_empty() && old_dir != new_dir && new_dir.exists() {
                    renamed_dirs = Some((old_dir, new_dir));
                }
            }
        }

        if let Err(err) = tx.commit() {
            // Compensate physical directory rename if SQLite commit failed
            if let Some((old_dir, new_dir)) = renamed_dirs {
                if new_dir.exists() && !old_dir.exists() {
                    let _ = fs::rename(&new_dir, &old_dir);
                }
            }
            return Err(err.into());
        }
        Ok(json!({
            "success": true,
            "message": "Updated person successfully",
        }))
    }

    pub fn delete_person(&self, person_id: i64) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;

        let row: Option<(String, String)> = tx
            .query_row(
                "SELECT COALESCE(display_name, ''), COALESCE(status, '') FROM persons WHERE person_id = ?1",
                params![person_id],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()?;
        let Some((display_name, status)) = row else {
            return Err(ApiError::NotFound("Person not found".to_string()));
        };

        let before = json!({
            "person_id": person_id,
            "display_name": display_name,
            "status": status,
        });

        tx.execute(
            "UPDATE persons SET status = 'deleted' WHERE person_id = ?1",
            params![person_id],
        )?;

        let unlinked: Vec<i64> = {
            let mut stmt = tx.prepare("SELECT subcluster_id FROM subclusters WHERE person_id = ?1")?;
            stmt.query_map(params![person_id], |r| r.get(0))?
                .filter_map(Result::ok)
                .collect()
        };
        tx.execute(
            "UPDATE subclusters SET person_id = NULL WHERE person_id = ?1",
            params![person_id],
        )?;

        let output_dir = ConfigStore::new(&tx).output_dir();
        let moved_files = delete_person_directory(&tx, person_id, Some(&display_name), &output_dir)?;

        add_event_log(
            &tx,
            "face_deleted",
            "user",
            "person",
            person_id,
            &json!({ "action": "delete_person", "delete_physical_photos": false }),
            Some(&before),
            Some(&json!({
                "person_id": person_id,
                "display_name": display_name,
                "status": "deleted",
                "unlinked_subclusters": unlinked,
                "moved_files": moved_files,
            })),
            None,
        )?;

        if let Err(err) = tx.commit() {
            for (old_s, new_s) in moved_files.iter().rev() {
                let _ = crate::library_paths::move_file_cross_fs(Path::new(new_s), Path::new(old_s));
            }
            return Err(err.into());
        }
        Ok(json!({
            "success": true,
            "message": "Deleted person successfully",
        }))
    }

    pub fn merge_persons(
        &self,
        source_person_id: i64,
        target_person_id: i64,
        batch_id: &str,
    ) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;

        let source: Option<(String, String)> = tx
            .query_row(
                "SELECT COALESCE(display_name, ''), COALESCE(status, '') FROM persons WHERE person_id = ?1",
                params![source_person_id],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()?;
        let target: Option<String> = tx
            .query_row(
                "SELECT COALESCE(display_name, '') FROM persons WHERE person_id = ?1",
                params![target_person_id],
                |r| r.get(0),
            )
            .optional()?;

        let (Some((src_name, src_status)), Some(tgt_name)) = (source, target) else {
            return Err(ApiError::NotFound(
                "One or both persons not found".to_string(),
            ));
        };

        let sub_ids: Vec<i64> = {
            let mut stmt = tx.prepare("SELECT subcluster_id FROM subclusters WHERE person_id = ?1")?;
            stmt.query_map(params![source_person_id], |r| r.get(0))?
                .filter_map(Result::ok)
                .collect()
        };

        tx.execute(
            "UPDATE subclusters SET person_id = ?1 WHERE person_id = ?2",
            params![target_person_id, source_person_id],
        )?;
        tx.execute(
            "UPDATE persons SET status = 'merged' WHERE person_id = ?1",
            params![source_person_id],
        )?;

        let mut sub_map = Map::new();
        for sid in &sub_ids {
            sub_map.insert(sid.to_string(), json!(source_person_id));
        }
        let before = json!({
            "person_id": source_person_id,
            "status": src_status,
            "subcluster_person_ids": Value::Object(sub_map),
        });

        let batch_opt = if batch_id.is_empty() {
            None
        } else {
            Some(batch_id)
        };
        let output_dir = ConfigStore::new(&tx).output_dir();
        let moved_files = merge_person_directory(
            &tx,
            source_person_id,
            Some(&src_name),
            target_person_id,
            Some(&tgt_name),
            &output_dir,
        )?;

        for sid in &sub_ids {
            add_event_log(
                &tx,
                "person_merge_confirmed",
                "user",
                "subcluster",
                *sid,
                &json!({ "action": "person_merge_subcluster", "merged_into": target_person_id }),
                Some(&json!({ "person_id": source_person_id })),
                Some(&json!({ "person_id": target_person_id })),
                batch_opt,
            )?;
        }
        add_event_log(
            &tx,
            "person_merge_confirmed",
            "user",
            "person",
            source_person_id,
            &json!({ "merged_into": target_person_id }),
            Some(&before),
            Some(&json!({
                "person_id": source_person_id,
                "status": "merged",
                "moved_files": moved_files,
            })),
            batch_opt,
        )?;

        if let Err(err) = tx.commit() {
            for (old_s, new_s) in moved_files.iter().rev() {
                let _ = crate::library_paths::move_file_cross_fs(Path::new(new_s), Path::new(old_s));
            }
            return Err(err.into());
        }
        Ok(json!({
            "success": true,
            "message": "Merged persons successfully",
        }))
    }

    pub fn add_sample(&self, person_id: i64, sample_path: &str) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let mut copied_sample: Option<PathBuf> = None;

        let res: ApiResult<()> = (|| {
            let tx = conn.transaction()?;
            let exists: bool = tx.query_row(
                "SELECT EXISTS(SELECT 1 FROM persons WHERE person_id = ?1)",
                params![person_id],
                |r| r.get(0),
            )?;
            if !exists {
                return Err(ApiError::NotFound("Person not found".to_string()));
            }
            let src = Path::new(sample_path);
            if sample_path.is_empty() || !src.is_file() {
                return Err(ApiError::Validation(
                    "Sample path does not exist".to_string(),
                ));
            }
            let dest_dir = home_dir().join(".facevault/samples").join(person_id.to_string());
            fs::create_dir_all(&dest_dir)?;
            let dest = dest_dir.join(src.file_name().unwrap_or_default());
            fs::copy(src, &dest)?;
            copied_sample = Some(dest.clone());

            let cfg = ConfigStore::new(&tx);
            let engines = self
                .engine_cache
                .get(&cfg.gpu_backend(), cfg.gpu_device_id())?;
            let analyzed = {
                let mut pair = lock_unpoisoned(&engines);
                pair.face.analyze_image_primary(&dest)?
            };
            let Some(primary) = analyzed else {
                return Err(ApiError::Validation(
                    "No face detected in sample image".to_string(),
                ));
            };
            let Some(vec) = primary.embedding else {
                return Err(ApiError::Validation(
                    "No face detected in sample image".to_string(),
                ));
            };

            let now = utc_now_str();
            let fhash = sha256_file(&dest)?;
            let photo_id: i64 = if let Some(existing_pid) = tx
                .query_row(
                    "SELECT photo_id FROM photos WHERE file_hash = ?1",
                    params![fhash],
                    |r| r.get(0),
                )
                .optional()?
            {
                existing_pid
            } else {
                tx.execute(
                    "INSERT INTO photos (file_path, file_hash, imported_at, status) VALUES (?1, ?2, ?3, 'active')",
                    params![dest.to_string_lossy().as_ref(), fhash, now],
                )?;
                tx.last_insert_rowid()
            };
            let mv = get_or_create_model_version(&tx, 512, MODEL_VERSION_TAG)?;
            tx.execute(
                "INSERT INTO embeddings (vector, dim, model_version_id) VALUES (?1, 512, ?2)",
                params![vec_to_bytes(&vec), mv],
            )?;
            let emb_id = tx.last_insert_rowid();
            tx.execute(
                "INSERT INTO faces (photo_id, bbox_x, bbox_y, bbox_w, bbox_h, detection_confidence, quality_score, pose_yaw, pose_pitch, embedding_id, model_version_id, created_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, 1.0, 0.0, 0.0, ?7, ?8, ?9)",
                params![
                    photo_id,
                    primary.bbox[0] as f64,
                    primary.bbox[1] as f64,
                    (primary.bbox[2] - primary.bbox[0]) as f64,
                    (primary.bbox[3] - primary.bbox[1]) as f64,
                    primary.det_score as f64,
                    emb_id,
                    mv,
                    now
                ],
            )?;
            let face_id = tx.last_insert_rowid();

            let max_ex = cfg.max_exemplars();
            let split_th = cfg.subcluster_split_threshold();
            let sub_id =
                assign_face_to_person_subclusters(&tx, person_id, face_id, &vec, max_ex, split_th)?;

            let (ex_ids, mcount, imean, istd): (String, i64, f64, f64) = tx.query_row(
                "SELECT COALESCE(exemplar_face_ids, '[]'), COALESCE(member_count, 0), COALESCE(intra_mean, 0.0), COALESCE(intra_std, 0.0)
                 FROM subclusters WHERE subcluster_id = ?1",
                params![sub_id],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
            )?;
            add_event_log(
                &tx,
                "exemplar_replaced",
                "user",
                "person",
                person_id,
                &json!({ "action": "add_sample", "sample_path": sample_path }),
                None,
                Some(&json!({
                    "subcluster_id": sub_id,
                    "exemplar_face_ids": ex_ids,
                    "member_count": mcount,
                    "intra_mean": imean,
                    "intra_std": istd,
                })),
                None,
            )?;
            tx.commit()?;
            Ok(())
        })();

        match res {
            Ok(()) => Ok(json!({
                "success": true,
                "message": format!("Added sample to person {person_id}"),
            })),
            Err(err) => {
                cleanup_copied_sample(copied_sample.as_deref());
                Err(err)
            }
        }
    }

    pub fn enroll_person(
        &self,
        name: Option<String>,
        sample_paths: Vec<String>,
        face_ids: Vec<i64>,
        person_id: Option<i64>,
    ) -> ApiResult<Value> {
        if sample_paths.is_empty() && face_ids.is_empty() {
            return Err(ApiError::Validation(
                "At least one sample path or face ID is required for enrollment".to_string(),
            ));
        }

        let clean_name = name.map(|s| s.trim().to_string());
        {
            let conn = self.db.open()?;
            if let Some(pid) = person_id {
                let status: Option<String> = conn
                    .query_row(
                        "SELECT COALESCE(status, '') FROM persons WHERE person_id = ?1",
                        params![pid],
                        |r| r.get(0),
                    )
                    .optional()?;
                if status.as_deref() != Some("active") {
                    return Err(ApiError::NotFound(format!(
                        "Person with ID {pid} not found"
                    )));
                }
            } else {
                let Some(ref nm) = clean_name else {
                    return Err(ApiError::Validation(
                        "Person name is required for new enrollment".to_string(),
                    ));
                };
                if nm.is_empty() {
                    return Err(ApiError::Validation(
                        "Person name is required for new enrollment".to_string(),
                    ));
                }
                let existing = active_person_names(&conn, None)?;
                validate_person_directory_name(Some(nm), &existing)?;
            }
        }

        let mut conn = self.db.open()?;
        let (enrolled_pid, display_name, samples_enrolled, primary_sub_id) =
            if !sample_paths.is_empty() {
                let (backend, device_id) = {
                    let cfg = ConfigStore::new(&conn);
                    (cfg.gpu_backend(), cfg.gpu_device_id())
                };
                let engines = self.engine_cache.get(&backend, device_id)?;
                let mut pair = lock_unpoisoned(&engines);
                enroll_person_tx(
                    &mut conn,
                    Some(&mut *pair),
                    clean_name.as_deref(),
                    &sample_paths,
                    &face_ids,
                    person_id,
                )?
            } else {
                enroll_person_tx(
                    &mut conn,
                    None,
                    clean_name.as_deref(),
                    &sample_paths,
                    &face_ids,
                    person_id,
                )?
            };

        self.reap_finished_work();
        let op_id = uuid::Uuid::new_v4().to_string();
        let cancel = Arc::new(AtomicBool::new(false));
        let record = json!({
            "id": op_id,
            "kind": "retroactive_match",
            "personId": enrolled_pid,
            "running": true,
            "finished": false,
            "cancelled": false,
            "total": 0,
            "processed": 0,
            "errors": 0,
            "autoMergedCount": 0,
            "suggestedCount": 0,
            "statusMessage": "Scanning library for matches...",
        });

        lock_unpoisoned(&self.operations).insert(op_id.clone(), record);
        lock_unpoisoned(&self.cancel_flags).insert(op_id.clone(), cancel.clone());

        let db = self.db.clone();
        let ops = self.operations.clone();
        let op_id_bg = op_id.clone();
        let handle = thread::spawn(move || {
            if cancel.load(Ordering::SeqCst) {
                Self::update_operation(
                    &ops,
                    &op_id_bg,
                    json!({
                        "running": false,
                        "finished": true,
                        "cancelled": true,
                        "statusMessage": "Retroactive match cancelled.",
                    }),
                );
                return;
            }
            let res = (|| -> ApiResult<(Vec<i64>, Vec<i64>, usize)> {
                let mut c = db.open()?;
                run_retroactive_match(&mut c, enrolled_pid, 0.35, 0.45)
            })();
            match res {
                Ok((auto_merged, suggested, total_scanned)) => {
                    Self::update_operation(
                        &ops,
                        &op_id_bg,
                        json!({
                            "running": false,
                            "finished": true,
                            "total": total_scanned,
                            "processed": total_scanned,
                            "autoMergedCount": auto_merged.len(),
                            "suggestedCount": suggested.len(),
                            "statusMessage": format!(
                                "Retroactive match complete: {} auto-merged, {} suggestions.",
                                auto_merged.len(),
                                suggested.len()
                            ),
                        }),
                    );
                }
                Err(err) => {
                    crate::logging::log_error(&format!("Retroactive match failed: {err}"));
                    Self::update_operation(
                        &ops,
                        &op_id_bg,
                        json!({
                            "running": false,
                            "finished": true,
                            "errors": 1,
                            "statusMessage": "Retroactive match failed due to an error.",
                        }),
                    );
                }
            }
        });
        lock_unpoisoned(&self.worker_handles).push(handle);

        Ok(json!({
            "success": true,
            "personId": enrolled_pid,
            "displayName": display_name,
            "samplesEnrolled": samples_enrolled,
            "primarySubclusterId": primary_sub_id,
            "retroOperationId": op_id,
        }))
    }

    pub fn get_staging_items(
        &self,
        filter_type: &str,
        tags: &[String],
        tag_mode: &str,
        source_state: &str,
        limit: usize,
        offset: usize,
    ) -> ApiResult<Value> {
        let conn = self.db.open()?;
        let mut sql = String::from(
            "SELECT staging_id, item_type, payload_json, COALESCE(created_at, ''),
                    photo_id, representative_face_id, subcluster_id,
                    preview_path, source_state, tags_json, review_state
             FROM staging_items
             WHERE resolution IS NULL",
        );
        let mut bind_vals: Vec<String> = Vec::new();
        if !filter_type.is_empty() && filter_type != "all" {
            bind_vals.push(filter_type.to_string());
            sql.push_str(&format!(" AND item_type = ?{}", bind_vals.len()));
        }
        if !source_state.is_empty() {
            bind_vals.push(source_state.to_string());
            sql.push_str(&format!(" AND source_state = ?{}", bind_vals.len()));
        }
        sql.push_str(" ORDER BY created_at ASC, staging_id ASC");

        let mut stmt = conn.prepare(&sql)?;
        let rows: Vec<StagingRow> = stmt
            .query_map(rusqlite::params_from_iter(bind_vals.iter()), |r| {
                Ok(StagingRow {
                    staging_id: r.get(0)?,
                    item_type: r.get::<_, Option<String>>(1)?.unwrap_or_default(),
                    payload_json: r.get(2)?,
                    created_at: r.get(3)?,
                    photo_id: r.get(4)?,
                    representative_face_id: r.get(5)?,
                    subcluster_id: r.get(6)?,
                    preview_path: r.get(7)?,
                    source_state: r.get(8)?,
                    tags_json: r.get(9)?,
                    review_state: r.get(10)?,
                })
            })?
            .filter_map(Result::ok)
            .collect();

        let requested_tags: HashSet<&str> = tags.iter().map(String::as_str).collect();
        let tag_filtered: Vec<StagingRow> = if requested_tags.is_empty() {
            rows
        } else {
            rows.into_iter()
                .filter(|r| matches_staging_tags(r.tags_json.as_deref(), &requested_tags, tag_mode))
                .collect()
        };

        // Prune orphaned / auto-assigned unidentified_group rows BEFORE computing total & paginating
        // so `total` always matches the true count of active review items.
        let now = utc_now_str();
        let mut live_items = Vec::with_capacity(tag_filtered.len());
        for item in tag_filtered {
            if item.item_type == "unidentified_group" {
                let p_val: Value =
                    serde_json::from_str(&item.payload_json).unwrap_or_else(|_| json!({}));
                let sub_id = item
                    .subcluster_id
                    .or_else(|| p_val.get("subcluster_id").and_then(|v| v.as_i64()));
                let sub_info: Option<(Option<i64>, i64, String)> = sub_id.and_then(|sid| {
                    conn.query_row(
                        "SELECT person_id, COALESCE(member_count, 0), COALESCE(status, '') FROM subclusters WHERE subcluster_id = ?1",
                        params![sid],
                        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
                    )
                    .optional()
                    .ok()
                    .flatten()
                });
                match sub_info {
                    None => {
                        let _ = conn.execute(
                            "UPDATE staging_items SET resolution = 'orphaned', resolved_at = ?1, review_state = 'resolved' WHERE staging_id = ?2",
                            params![now, item.staging_id],
                        );
                        continue;
                    }
                    Some((_, mcount, _)) if mcount == 0 => {
                        let _ = conn.execute(
                            "UPDATE staging_items SET resolution = 'orphaned', resolved_at = ?1, review_state = 'resolved' WHERE staging_id = ?2",
                            params![now, item.staging_id],
                        );
                        continue;
                    }
                    Some((Some(pid), _, st)) if st == "active" => {
                        let _ = conn.execute(
                            "UPDATE staging_items SET resolution = ?1, resolved_at = ?2, review_state = 'resolved' WHERE staging_id = ?3",
                            params![format!("auto_assigned:{pid}"), now, item.staging_id],
                        );
                        continue;
                    }
                    _ => {}
                }
            } else if item.item_type == "uncertain_face" {
                let p_val: Value =
                    serde_json::from_str(&item.payload_json).unwrap_or_else(|_| json!({}));
                let fid = item
                    .representative_face_id
                    .or_else(|| p_val.get("face_id").and_then(|v| v.as_i64()));
                if let Some(fid) = fid {
                    let exists: Option<i64> = conn
                        .query_row(
                            "SELECT 1 FROM faces WHERE face_id = ?1",
                            params![fid],
                            |r| r.get(0),
                        )
                        .optional()
                        .ok()
                        .flatten();
                    if exists.is_none() {
                        let _ = conn.execute(
                            "UPDATE staging_items SET resolution = 'orphaned', resolved_at = ?1, review_state = 'resolved' WHERE staging_id = ?2",
                            params![now, item.staging_id],
                        );
                        continue;
                    }
                }
            }
            live_items.push(item);
        }

        let total = live_items.len();
        let page = live_items.into_iter().skip(offset).take(limit);

        let mut result = Vec::new();
        for item in page {

            let mut display = build_staging_display_payload(&conn, &item);
            let src_state = item
                .source_state
                .clone()
                .filter(|s| !s.is_empty())
                .or_else(|| {
                    display
                        .get("source_state")
                        .and_then(|v| v.as_str())
                        .map(String::from)
                })
                .unwrap_or_default();
            let item_tags = parse_staging_tags(item.tags_json.as_deref());
            if let Some(obj) = display.as_object_mut() {
                obj.insert("source_state".to_string(), json!(src_state));
                obj.insert("tags".to_string(), json!(item_tags));
            }
            let preview_path = display
                .get("preview_path")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();

            result.push(json!({
                "id": item.staging_id,
                "itemType": item.item_type,
                "payloadJson": serde_json::to_string(&display)?,
                "createdAt": item.created_at,
                "photoId": item.photo_id.unwrap_or(0),
                "representativeFaceId": item.representative_face_id.unwrap_or(0),
                "previewPath": preview_path,
                "sourceState": src_state,
                "tags": item_tags,
                "reviewState": item.review_state.unwrap_or_default(),
            }));
        }

        Ok(json!({
            "items": result,
            "limit": limit,
            "offset": offset,
            "total": total,
        }))
    }

    pub fn resolve_staging_items(
        &self,
        staging_ids: &[i64],
        resolution: &str,
    ) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;
        let mut planner = StagingAllocationService::new(&tx, None);
        let mut allocation_results = Vec::new();
        let now = utc_now_str();

        let outcome: ApiResult<()> = (|| {
            for &sid in staging_ids {
                let row: Option<(String, String, Option<i64>, Option<i64>, Option<i64>, Option<String>)> = tx
                    .query_row(
                        "SELECT COALESCE(item_type, ''), payload_json, photo_id, representative_face_id, subcluster_id, preview_path
                         FROM staging_items WHERE staging_id = ?1",
                        params![sid],
                        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?, r.get(5)?)),
                    )
                    .optional()?;
                let Some((item_type, payload_json, item_photo_id, item_rep_face_id, item_sub_id, preview_path)) = row else {
                    continue;
                };

                if matches!(resolution, "dismiss" | "ignored" | "rejected") {
                    delete_staging_preview(&tx, sid, preview_path.as_deref());
                    let payload: Value =
                        serde_json::from_str(&payload_json).unwrap_or_else(|_| json!({}));
                    let sub_id = item_sub_id
                        .or_else(|| payload.get("subcluster_id").and_then(|v| v.as_i64()));
                    if let Some(sub) = sub_id {
                        tx.execute(
                            "UPDATE subclusters SET status = 'dismissed' WHERE subcluster_id = ?1",
                            params![sub],
                        )?;
                    }
                } else {
                    let payload: Value =
                        serde_json::from_str(&payload_json).unwrap_or_else(|_| json!({}));
                    let person_id = resolve_person_from_resolution(&tx, resolution)?;

                    if item_type == "suggested_split" && resolution.starts_with("split:") {
                        apply_suggested_split(&tx, sid, &payload, resolution)?;
                        if let Some(groups) = payload.get("proposed_clusters").and_then(|v| v.as_array()) {
                            for g in groups {
                                if let Some(fids) = g.as_array() {
                                    for fv in fids {
                                        if let Some(fid) = fv.as_i64() {
                                            if let Ok(Some(pid)) = tx
                                                .query_row(
                                                    "SELECT photo_id FROM faces WHERE face_id = ?1",
                                                    params![fid],
                                                    |r| r.get::<_, Option<i64>>(0),
                                                )
                                                .optional()
                                                .map(Option::flatten)
                                            {
                                                allocation_results.push(planner.allocate_photo(pid, &[]));
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    } else if item_type == "unidentified_group" {
                        let sub_id = item_sub_id
                            .or_else(|| payload.get("subcluster_id").and_then(|v| v.as_i64()));
                        let sub_row: Option<(Option<i64>, i64, String)> = sub_id.and_then(|s| {
                            tx.query_row(
                                "SELECT person_id, COALESCE(member_count, 0), COALESCE(status, '') FROM subclusters WHERE subcluster_id = ?1",
                                params![s],
                                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
                            )
                            .optional()
                            .ok()
                            .flatten()
                        });
                        let Some((sub_pid, mcount, sub_status)) = sub_row else {
                            tx.execute(
                                "UPDATE staging_items SET resolution = 'orphaned', resolved_at = ?1, review_state = 'resolved' WHERE staging_id = ?2",
                                params![now, sid],
                            )?;
                            continue;
                        };
                        let sub_id = sub_id.unwrap();
                        if sub_status == "inactive" || mcount == 0 {
                            tx.execute(
                                "UPDATE staging_items SET resolution = 'inactive', resolved_at = ?1, review_state = 'resolved' WHERE staging_id = ?2",
                                params![now, sid],
                            )?;
                            continue;
                        }
                        if let Some(pid) = person_id {
                            tx.execute(
                                "UPDATE subclusters SET person_id = ?1, status = 'active' WHERE subcluster_id = ?2",
                                params![pid, sub_id],
                            )?;
                            tx.execute(
                                "UPDATE persons SET primary_subcluster_id = COALESCE(primary_subcluster_id, ?1) WHERE person_id = ?2",
                                params![sub_id, pid],
                            )?;
                            let results = planner.allocate_group(sub_id, pid);
                            let err = results.iter().find_map(|r| r.error.clone());
                            allocation_results.extend(results);
                            if let Some(e) = err {
                                return Err(ApiError::Validation(e));
                            }
                        } else if resolution == "accepted" {
                            if let Some(pid) = sub_pid {
                                let results = planner.allocate_group(sub_id, pid);
                                let err = results.iter().find_map(|r| r.error.clone());
                                allocation_results.extend(results);
                                if let Some(e) = err {
                                    return Err(ApiError::Validation(e));
                                }
                            }
                        }
                    } else if let Some(pid) = person_id {
                        if item_type == "body_hint" || item_type == "uncertain_face" {
                            let face_id = item_rep_face_id
                                .or_else(|| payload.get("face_id").and_then(|v| v.as_i64()));
                            let mut photo_id = item_photo_id
                                .or_else(|| payload.get("photo_id").and_then(|v| v.as_i64()));
                            if photo_id.is_none() {
                                if let Some(fid) = face_id {
                                    photo_id = tx
                                        .query_row(
                                            "SELECT photo_id FROM faces WHERE face_id = ?1",
                                            params![fid],
                                            |r| r.get::<_, Option<i64>>(0),
                                        )
                                        .optional()?
                                        .flatten();
                                }
                            }
                            let Some(photo_id) = photo_id else {
                                return Err(ApiError::Validation(
                                    "Staging photo is unavailable".to_string(),
                                ));
                            };
                            let exists: bool = tx.query_row(
                                "SELECT EXISTS(SELECT 1 FROM photo_identity_assignments WHERE photo_id = ?1 AND person_id = ?2 AND evidence_type = 'body_hint' AND face_id IS ?3)",
                                params![photo_id, pid, face_id],
                                |r| r.get(0),
                            )?;
                            if !exists {
                                tx.execute(
                                    "INSERT INTO photo_identity_assignments (photo_id, person_id, evidence_type, face_id, assignment_method, authority)
                                     VALUES (?1, ?2, 'body_hint', ?3, 'staging_resolution', 'manual')",
                                    params![photo_id, pid, face_id],
                                )?;
                            }
                            if item_type == "uncertain_face" {
                                if let Some(fid) = face_id {
                                    if let Ok(Some(blob)) = tx
                                        .query_row(
                                            "SELECT e.vector FROM faces f JOIN embeddings e ON e.embedding_id = f.embedding_id WHERE f.face_id = ?1",
                                            params![fid],
                                            |r| r.get::<_, Vec<u8>>(0),
                                        )
                                        .optional()
                                    {
                                        let emb = bytes_to_vec(&blob);
                                        if !emb.is_empty() {
                                            let cfg = ConfigStore::new(&tx);
                                            assign_face_to_person_subclusters(
                                                &tx,
                                                pid,
                                                fid,
                                                &emb,
                                                cfg.max_exemplars(),
                                                cfg.subcluster_split_threshold(),
                                            )?;
                                        }
                                    }
                                }
                            }
                            let res = planner.allocate_photo(photo_id, &[]);
                            let err = res.error.clone();
                            allocation_results.push(res);
                            if let Some(e) = err {
                                return Err(ApiError::Validation(e));
                            }
                        } else if item_type == "bulk_import_onboarding" {
                            let sub_id = item_sub_id
                                .or_else(|| payload.get("subcluster_id").and_then(|v| v.as_i64()));
                            let exists = sub_id
                                .and_then(|s| {
                                    tx.query_row(
                                        "SELECT 1 FROM subclusters WHERE subcluster_id = ?1",
                                        params![s],
                                        |r| r.get::<_, i64>(0),
                                    )
                                    .optional()
                                    .ok()
                                    .flatten()
                                })
                                .is_some();
                            if !exists {
                                tx.execute(
                                    "UPDATE staging_items SET resolution = 'orphaned', resolved_at = ?1, review_state = 'resolved' WHERE staging_id = ?2",
                                    params![now, sid],
                                )?;
                                continue;
                            }
                            let sub_id = sub_id.unwrap();
                            tx.execute(
                                "UPDATE subclusters SET person_id = ?1, status = 'active' WHERE subcluster_id = ?2",
                                params![pid, sub_id],
                            )?;
                            let results = planner.allocate_group(sub_id, pid);
                            let err = results.iter().find_map(|r| r.error.clone());
                            allocation_results.extend(results);
                            if let Some(e) = err {
                                return Err(ApiError::Validation(e));
                            }
                        }
                    }
                }

                tx.execute(
                    "UPDATE staging_items SET resolution = ?1, resolved_at = ?2, review_state = 'resolved' WHERE staging_id = ?3",
                    params![resolution, now, sid],
                )?;
            }
            Ok(())
        })();

        let mut journal = planner.into_journal();
        match outcome {
            Ok(()) => {
                if let Err(err) = tx.commit() {
                    journal.rollback();
                    return Err(ApiError::internal_msg(err.to_string()));
                }
                let op_ids: Vec<String> = allocation_results
                    .iter()
                    .filter_map(|r| r.operation_id.clone())
                    .collect();
                if !op_ids.is_empty() {
                    journal.complete(&op_ids);
                }
                Ok(json!({
                    "success": true,
                    "message": "Resolved staging items successfully.",
                }))
            }
            Err(err) => {
                journal.rollback();
                let _ = tx.rollback();
                Err(err)
            }
        }
    }

    pub fn auto_classify_staging(&self) -> ApiResult<Value> {
        let mut matched_by_person: HashMap<i64, Vec<i64>> = HashMap::new();
        {
            let conn = self.db.open()?;
            let unresolved: Vec<(i64, String, String, Option<i64>, Option<i64>)> = {
                let mut stmt = conn.prepare(
                    "SELECT staging_id, COALESCE(item_type, ''), payload_json, representative_face_id, subcluster_id
                     FROM staging_items WHERE resolution IS NULL ORDER BY created_at, staging_id",
                )?;
                stmt.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?)))?
                    .filter_map(Result::ok)
                    .collect()
            };

            if unresolved.is_empty() {
                return Ok(json!({
                    "success": true,
                    "classifiedCount": 0,
                    "remainingCount": 0,
                    "message": "No unresolved staging items found.",
                }));
            }

            let mut versioned: HashMap<i64, Vec<(i64, i64, Vec<Vec<f32>>, f32)>> = HashMap::new();

            for (sid, item_type, payload_json, rep_fid, sub_id_col) in unresolved {
                let payload: Value =
                    serde_json::from_str(&payload_json).unwrap_or_else(|_| json!({}));
                let mut target_pid: Option<i64> = None;

                if item_type == "uncertain_face" || item_type == "body_hint" {
                    let fid = rep_fid.or_else(|| payload.get("face_id").and_then(|v| v.as_i64()));
                    if let Some(fid) = fid {
                        if let Ok(Some((blob, Some(mv_id)))) = conn
                            .query_row(
                                "SELECT e.vector, e.model_version_id
                                 FROM faces f JOIN embeddings e ON e.embedding_id = f.embedding_id
                                 WHERE f.face_id = ?1",
                                params![fid],
                                |r| Ok((r.get::<_, Vec<u8>>(0)?, r.get::<_, Option<i64>>(1)?)),
                            )
                            .optional()
                        {
                            let emb = bytes_to_vec(&blob);
                            if !emb.is_empty() {
                                let subs = get_or_load_versioned_subs(&conn, &mut versioned, mv_id);
                                let mut best_d = 1.0f32;
                                let mut best_candidate: Option<(i64, f32)> = None;
                                for (_, pid, exs, th) in subs {
                                    for ex in exs {
                                        let d = cosine_distance(&emb, ex);
                                        if d < best_d {
                                            best_d = d;
                                            best_candidate = Some((*pid, *th));
                                        }
                                    }
                                }
                                if let Some((pid, th)) = best_candidate {
                                    if best_d <= th {
                                        target_pid = Some(pid);
                                    }
                                }
                            }
                        }
                    }
                } else if item_type == "unidentified_group"
                    || item_type == "bulk_import_onboarding"
                {
                    let sub_id =
                        sub_id_col.or_else(|| payload.get("subcluster_id").and_then(|v| v.as_i64()));
                    if let Some(sub_id) = sub_id {
                        let status: Option<String> = conn
                            .query_row(
                                "SELECT COALESCE(status, '') FROM subclusters WHERE subcluster_id = ?1",
                                params![sub_id],
                                |r| r.get(0),
                            )
                            .optional()?;
                        if status.as_deref() != Some("inactive") && status.is_some() {
                            let group_embs: Vec<(Vec<f32>, i64)> = {
                                let mut stmt = conn.prepare(
                                    "SELECT e.vector, e.model_version_id
                                     FROM subcluster_members sm
                                     JOIN faces f ON f.face_id = sm.face_id
                                     JOIN embeddings e ON e.embedding_id = f.embedding_id
                                     WHERE sm.subcluster_id = ?1 AND e.model_version_id IS NOT NULL",
                                )?;
                                stmt.query_map(params![sub_id], |r| {
                                    Ok((r.get::<_, Vec<u8>>(0)?, r.get::<_, i64>(1)?))
                                })?
                                .filter_map(Result::ok)
                                .map(|(b, mv)| (bytes_to_vec(&b), mv))
                                .filter(|(v, _)| !v.is_empty())
                                .collect()
                            };
                            if !group_embs.is_empty() {
                                let mut cand_dists: HashMap<i64, (i64, f32, Vec<f32>)> =
                                    HashMap::new();
                                for (g_emb, mv_id) in &group_embs {
                                    for (psub_id, pid, exs, th) in
                                        get_or_load_versioned_subs(&conn, &mut versioned, *mv_id)
                                    {
                                        let min_d = exs
                                            .iter()
                                            .map(|ex| cosine_distance(g_emb, ex))
                                            .fold(1.0f32, f32::min);
                                        cand_dists
                                            .entry(*psub_id)
                                            .or_insert_with(|| (*pid, *th, Vec::new()))
                                            .2
                                            .push(min_d);
                                    }
                                }
                                let min_needed = ((group_embs.len() as f32 * 0.6).ceil() as usize).max(1);
                                let mut best_count = 0usize;
                                let mut best_avg = 1.0f32;
                                let mut best_pid: Option<i64> = None;
                                for (_, (pid, th, dists)) in cand_dists {
                                    let matching = dists.iter().filter(|&&d| d <= th).count();
                                    let avg = dists.iter().sum::<f32>() / dists.len() as f32;
                                    if matching >= min_needed && avg <= th {
                                        if matching > best_count
                                            || (matching == best_count && avg < best_avg)
                                        {
                                            best_count = matching;
                                            best_avg = avg;
                                            best_pid = Some(pid);
                                        }
                                    }
                                }
                                target_pid = best_pid;
                            }
                        }
                    }
                }

                if let Some(pid) = target_pid {
                    matched_by_person.entry(pid).or_default().push(sid);
                }
            }
        }

        let mut total_classified = 0usize;
        for (pid, sids) in matched_by_person {
            if self
                .resolve_staging_items(&sids, &format!("assign:{pid}"))
                .is_ok()
            {
                total_classified += sids.len();
            }
        }

        let mut conn2 = self.db.open()?;
        let consolidated = consolidate_unidentified_staging(&mut conn2).unwrap_or(0);
        let refreshed_previews =
            refresh_video_staging_previews(&conn2, &self.engine_cache).unwrap_or(0);
        let remaining: i64 = conn2.query_row(
            "SELECT COUNT(*) FROM staging_items WHERE resolution IS NULL",
            [],
            |r| r.get(0),
        )?;

        Ok(json!({
            "success": true,
            "classifiedCount": total_classified,
            "consolidatedCount": consolidated,
            "refreshedVideoPreviews": refreshed_previews,
            "remainingCount": remaining,
            "message": format!("Successfully auto-classified {total_classified} item(s) to known persons, merged {consolidated} duplicate unidentified item(s), and updated {refreshed_previews} video face preview(s). {remaining} item(s) remaining."),
        }))
    }

    pub fn check_staging_replacement(
        &self,
        staging_id: i64,
        replacement_path: &str,
    ) -> ApiResult<Value> {
        let conn = self.db.open()?;
        let exists: bool = conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM staging_items WHERE staging_id = ?1)",
            params![staging_id],
            |r| r.get(0),
        )?;
        if !exists {
            return Err(ApiError::NotFound("Staging item not found".to_string()));
        }
        let check = StagingMediaService::new(&conn).check_replacement(
            staging_id,
            Path::new(replacement_path),
            &self.engine_cache,
        );
        Ok(json!({
            "accepted": check.accepted,
            "confirmationRequired": check.confirmation_required,
            "distance": check.distance,
            "message": "",
        }))
    }

    pub fn attach_staging_replacement(
        &self,
        staging_id: i64,
        replacement_path: &str,
        confirmed: bool,
    ) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;
        let row: Option<(Option<String>, Option<String>)> = tx
            .query_row(
                "SELECT resolved_at, resolution FROM staging_items WHERE staging_id = ?1",
                params![staging_id],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()?;
        let Some((resolved_at, resolution)) = row else {
            return Err(ApiError::NotFound("Staging item not found".to_string()));
        };
        if resolved_at.is_some() || resolution.as_deref().map(|s| !s.is_empty()).unwrap_or(false) {
            return Err(ApiError::Validation(
                "Resolved staging items cannot accept replacements".to_string(),
            ));
        }

        let res = StagingMediaService::new(&tx).attach_replacement(
            staging_id,
            Path::new(replacement_path),
            confirmed,
            &self.engine_cache,
        );
        if res.state == "replacement_rejected" {
            return Err(ApiError::Validation("Replacement was rejected".to_string()));
        }
        tx.execute(
            "UPDATE staging_items SET review_state = 'replacement_pending' WHERE staging_id = ?1",
            params![staging_id],
        )?;
        tx.commit()?;
        Ok(json!({
            "success": true,
            "message": "Replacement attached; review remains pending.",
        }))
    }

    pub fn approve_merge_suggestion(&self, staging_id: i64) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;
        let row: Option<(String, String, Option<i64>)> = tx
            .query_row(
                "SELECT COALESCE(item_type, ''), payload_json, subcluster_id FROM staging_items WHERE staging_id = ?1",
                params![staging_id],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .optional()?;
        let Some((item_type, payload_json, sub_id)) = row else {
            return Err(ApiError::NotFound(
                "Merge suggestion staging item not found".to_string(),
            ));
        };
        if item_type != "merge_suggestion" {
            return Err(ApiError::NotFound(
                "Merge suggestion staging item not found".to_string(),
            ));
        }
        let payload: Value = serde_json::from_str(&payload_json).unwrap_or_else(|_| json!({}));
        let Some(target_pid) = payload.get("target_person_id").and_then(|v| v.as_i64()) else {
            return Err(ApiError::Validation(
                "Missing target_person_id in suggestion payload".to_string(),
            ));
        };
        let person_exists: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM persons WHERE person_id = ?1)",
            params![target_pid],
            |r| r.get(0),
        )?;
        if !person_exists {
            return Err(ApiError::NotFound(format!(
                "Target person {target_pid} not found"
            )));
        }
        let Some(sub_id) = sub_id else {
            return Err(ApiError::NotFound("Subcluster not found".to_string()));
        };
        let sub_exists: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM subclusters WHERE subcluster_id = ?1)",
            params![sub_id],
            |r| r.get(0),
        )?;
        if !sub_exists {
            return Err(ApiError::NotFound(format!("Subcluster {sub_id} not found")));
        }

        let now = utc_now_str();
        tx.execute(
            "UPDATE subclusters SET person_id = ?1, status = 'active', updated_at = ?2 WHERE subcluster_id = ?3",
            params![target_pid, now, sub_id],
        )?;
        tx.execute(
            "UPDATE staging_items SET review_state = 'approved', resolution = 'approved', resolved_at = ?1 WHERE staging_id = ?2",
            params![now, staging_id],
        )?;
        tx.execute(
            "UPDATE staging_items SET resolution = ?1, resolved_at = ?2, review_state = 'resolved'
             WHERE subcluster_id = ?3 AND resolution IS NULL AND item_type = 'unidentified_group'",
            params![format!("auto_assigned:{target_pid}"), now, sub_id],
        )?;
        assign_subcluster_faces_to_person(&tx, sub_id, target_pid, "smart_merge_approval", "manual")?;

        let mut planner = StagingAllocationService::new(&tx, None);
        let allocs = planner.allocate_group(sub_id, target_pid);
        let op_ids: Vec<String> = allocs
            .iter()
            .filter(|a| a.error.is_none())
            .filter_map(|a| a.operation_id.clone())
            .collect();
        let mut journal = planner.into_journal();

        add_event_log(
            &tx,
            "merge_suggestion_approved",
            "user",
            "subcluster",
            sub_id,
            &json!({ "staging_id": staging_id, "target_person_id": target_pid }),
            None,
            None,
            None,
        )?;
        if let Err(err) = tx.commit() {
            journal.rollback();
            return Err(err.into());
        }
        if !op_ids.is_empty() {
            journal.complete(&op_ids);
        }
        Ok(json!({
            "success": true,
            "message": format!("Subcluster {sub_id} merged into person {target_pid}"),
        }))
    }

    pub fn dismiss_merge_suggestion(&self, staging_id: i64) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;
        let row: Option<(String, Option<i64>)> = tx
            .query_row(
                "SELECT COALESCE(item_type, ''), subcluster_id FROM staging_items WHERE staging_id = ?1",
                params![staging_id],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()?;
        let Some((item_type, sub_id)) = row else {
            return Err(ApiError::NotFound(
                "Merge suggestion staging item not found".to_string(),
            ));
        };
        if item_type != "merge_suggestion" {
            return Err(ApiError::NotFound(
                "Merge suggestion staging item not found".to_string(),
            ));
        }
        let now = utc_now_str();
        tx.execute(
            "UPDATE staging_items SET review_state = 'dismissed', resolution = 'dismissed', resolved_at = ?1 WHERE staging_id = ?2",
            params![now, staging_id],
        )?;
        add_event_log(
            &tx,
            "merge_suggestion_dismissed",
            "user",
            "staging_item",
            staging_id,
            &json!({ "subcluster_id": sub_id }),
            None,
            None,
            None,
        )?;
        tx.commit()?;
        Ok(json!({
            "success": true,
            "message": format!("Suggestion {staging_id} dismissed"),
        }))
    }

    pub fn approve_all_merge_suggestions(&self) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;
        let pending: Vec<(i64, String, Option<i64>)> = {
            let mut stmt = tx.prepare(
                "SELECT staging_id, payload_json, subcluster_id
                 FROM staging_items
                 WHERE item_type = 'merge_suggestion' AND review_state = 'pending'",
            )?;
            stmt.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))?
                .filter_map(Result::ok)
                .collect()
        };

        let now = utc_now_str();
        let mut approved_count = 0usize;
        let mut planner = StagingAllocationService::new(&tx, None);
        let mut op_ids: Vec<String> = Vec::new();
        for (sid, payload_json, sub_id_opt) in pending {
            let payload: Value = serde_json::from_str(&payload_json).unwrap_or_else(|_| json!({}));
            if let (Some(target_pid), Some(sub_id)) = (
                payload.get("target_person_id").and_then(|v| v.as_i64()),
                sub_id_opt,
            ) {
                let p_ok: bool = tx.query_row(
                    "SELECT EXISTS(SELECT 1 FROM persons WHERE person_id = ?1)",
                    params![target_pid],
                    |r| r.get(0),
                )?;
                let s_ok: bool = tx.query_row(
                    "SELECT EXISTS(SELECT 1 FROM subclusters WHERE subcluster_id = ?1)",
                    params![sub_id],
                    |r| r.get(0),
                )?;
                if p_ok && s_ok {
                    tx.execute(
                        "UPDATE subclusters SET person_id = ?1, status = 'active', updated_at = ?2 WHERE subcluster_id = ?3",
                        params![target_pid, now, sub_id],
                    )?;
                    tx.execute(
                        "UPDATE staging_items SET review_state = 'approved', resolution = 'approved', resolved_at = ?1 WHERE staging_id = ?2",
                        params![now, sid],
                    )?;
                    tx.execute(
                        "UPDATE staging_items SET resolution = ?1, resolved_at = ?2, review_state = 'resolved'
                         WHERE subcluster_id = ?3 AND resolution IS NULL AND item_type = 'unidentified_group'",
                        params![format!("auto_assigned:{target_pid}"), now, sub_id],
                    )?;
                    assign_subcluster_faces_to_person(
                        &tx,
                        sub_id,
                        target_pid,
                        "smart_merge_approval",
                        "manual",
                    )?;
                    for a in planner.allocate_group(sub_id, target_pid) {
                        if a.error.is_none() {
                            if let Some(oid) = a.operation_id {
                                op_ids.push(oid);
                            }
                        }
                    }
                    approved_count += 1;
                }
            }
        }
        let mut journal = planner.into_journal();

        add_event_log(
            &tx,
            "merge_suggestions_batch_approved",
            "user",
            "staging_item",
            0,
            &json!({ "approved_count": approved_count }),
            None,
            None,
            None,
        )?;
        if let Err(err) = tx.commit() {
            journal.rollback();
            return Err(err.into());
        }
        if !op_ids.is_empty() {
            journal.complete(&op_ids);
        }
        Ok(json!({
            "success": true,
            "approvedCount": approved_count,
            "approved_count": approved_count,
        }))
    }

    pub fn get_events(&self, filter_actor: &str, limit: usize, offset: usize) -> ApiResult<Value> {
        let conn = self.db.open()?;
        let (total, rows): (i64, Vec<EventRow>) = if filter_actor.is_empty() || filter_actor == "all" {
            let total: i64 = conn.query_row("SELECT COUNT(*) FROM event_log", [], |r| r.get(0))?;
            let mut stmt = conn.prepare(
                "SELECT event_id, ts, event_type, COALESCE(actor, ''), target_type, target_id,
                        COALESCE(before_state, ''), COALESCE(after_state, ''), COALESCE(trigger_reason, ''), COALESCE(batch_id, '')
                 FROM event_log ORDER BY event_id DESC LIMIT ?1 OFFSET ?2",
            )?;
            let rows = stmt
                .query_map(params![limit as i64, offset as i64], map_event_row)?
                .filter_map(Result::ok)
                .collect();
            (total, rows)
        } else {
            let total: i64 = conn.query_row(
                "SELECT COUNT(*) FROM event_log WHERE actor = ?1",
                params![filter_actor],
                |r| r.get(0),
            )?;
            let mut stmt = conn.prepare(
                "SELECT event_id, ts, event_type, COALESCE(actor, ''), target_type, target_id,
                        COALESCE(before_state, ''), COALESCE(after_state, ''), COALESCE(trigger_reason, ''), COALESCE(batch_id, '')
                 FROM event_log WHERE actor = ?1 ORDER BY event_id DESC LIMIT ?2 OFFSET ?3",
            )?;
            let rows = stmt
                .query_map(params![filter_actor, limit as i64, offset as i64], map_event_row)?
                .filter_map(Result::ok)
                .collect();
            (total, rows)
        };

        let mut items = Vec::with_capacity(rows.len());
        for log in rows {
            let mut malformed = Vec::new();
            for (label, raw) in [
                ("before_state", &log.before_state),
                ("after_state", &log.after_state),
                ("trigger_reason", &log.trigger_reason),
            ] {
                if !raw.is_empty() && serde_json::from_str::<Value>(raw).is_err() {
                    malformed.push(label);
                }
            }
            let (event_type, trigger_reason) = if !malformed.is_empty() {
                (
                    "data_error".to_string(),
                    serde_json::to_string(&json!({
                        "data_error": malformed,
                        "raw_after_state": log.after_state,
                        "raw_before_state": log.before_state,
                        "raw_trigger_reason": log.trigger_reason,
                    }))?,
                )
            } else {
                (log.event_type, log.trigger_reason)
            };
            items.push(json!({
                "eventId": log.event_id,
                "timestamp": log.ts,
                "eventType": event_type,
                "actor": log.actor,
                "targetType": log.target_type,
                "targetId": log.target_id,
                "beforeState": log.before_state,
                "afterState": log.after_state,
                "triggerReason": trigger_reason,
                "batchId": log.batch_id,
            }));
        }

        Ok(json!({
            "items": items,
            "limit": limit,
            "offset": offset,
            "total": total,
        }))
    }

    pub fn undo(&self, event_id: i64) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;
        let result = core_undo_event(&tx, event_id)?;
        if !result.restored && result.status == "not_found" {
            return Err(ApiError::NotFound(result.message));
        }
        tx.commit()?;
        let message = serde_json::to_string(&json!({
            "event_id": result.event_id,
            "message": result.message,
            "status": result.status,
        }))?;
        Ok(json!({
            "success": result.restored,
            "message": message,
        }))
    }

    pub fn undo_batch(&self, batch_id: &str) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;
        let results = core_undo_batch(&tx, batch_id)?;
        tx.commit()?;
        let all_restored = results.iter().all(|r| r.restored);
        let items: Vec<Value> = results
            .into_iter()
            .map(|r| {
                json!({
                    "event_id": r.event_id,
                    "message": r.message,
                    "status": r.status,
                })
            })
            .collect();
        let summary = serde_json::to_string(&json!({
            "batch_id": batch_id,
            "results": items,
        }))?;
        Ok(json!({
            "success": all_restored,
            "message": summary,
        }))
    }

    pub fn assign_faces(
        &self,
        face_ids: &[i64],
        person_id: i64,
        subcluster_id: i64,
        _request_id: &str,
    ) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;
        let cfg = ConfigStore::new(&tx);

        let has_person = if person_id > 0 {
            tx.query_row(
                "SELECT EXISTS(SELECT 1 FROM persons WHERE person_id = ?1)",
                params![person_id],
                |r| r.get::<_, bool>(0),
            )?
        } else {
            false
        };

        let mut target_sub = if subcluster_id > 0 {
            let exists: bool = tx.query_row(
                "SELECT EXISTS(SELECT 1 FROM subclusters WHERE subcluster_id = ?1)",
                params![subcluster_id],
                |r| r.get(0),
            )?;
            if exists { Some(subcluster_id) } else { None }
        } else {
            None
        };

        if target_sub.is_none() && has_person {
            target_sub = tx
                .query_row(
                    "SELECT subcluster_id FROM subclusters WHERE person_id = ?1 AND status = 'active' LIMIT 1",
                    params![person_id],
                    |r| r.get(0),
                )
                .optional()?;
        }

        if target_sub.is_none() && !has_person {
            return Err(ApiError::NotFound(
                "Target subcluster or person not found".to_string(),
            ));
        }

        let max_ex = cfg.max_exemplars();
        let split_th = cfg.subcluster_split_threshold();
        let now = utc_now_str();
        let mut assigned = 0usize;

        for &fid in face_ids {
            let face_emb: Option<Option<Vec<u8>>> = tx
                .query_row(
                    "SELECT e.vector FROM faces f LEFT JOIN embeddings e ON e.embedding_id = f.embedding_id WHERE f.face_id = ?1",
                    params![fid],
                    |r| r.get(0),
                )
                .optional()?;
            let Some(blob_opt) = face_emb else {
                continue;
            };
            if has_person {
                if let Some(blob) = blob_opt {
                    let v = bytes_to_vec(&blob);
                    if !v.is_empty() {
                        assign_face_to_person_subclusters(&tx, person_id, fid, &v, max_ex, split_th)?;
                        assigned += 1;
                        continue;
                    }
                }
            }
            if let Some(sid) = target_sub {
                let inserted = tx.execute(
                    "INSERT OR IGNORE INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
                     VALUES (?1, ?2, 0.0, 'manual', ?3)",
                    params![sid, fid, now],
                )?;
                if inserted > 0 {
                    tx.execute(
                        "UPDATE subclusters SET member_count = COALESCE(member_count, 0) + 1 WHERE subcluster_id = ?1",
                        params![sid],
                    )?;
                    assigned += 1;
                }
            }
        }

        tx.commit()?;
        Ok(json!({
            "success": true,
            "message": format!("Assigned {assigned} face(s)"),
        }))
    }

    pub fn preview_composite_action(
        &self,
        action_type: &str,
        source_person_id: i64,
        target_person_id: i64,
        target_ids: &[i64],
        _request_id: &str,
    ) -> ApiResult<Value> {
        let conn = self.db.open()?;
        let (allowed, preview) = if action_type == "merge_persons" {
            let source: Option<(Option<String>, Option<String>)> = conn
                .query_row(
                    "SELECT display_name, status FROM persons WHERE person_id = ?1",
                    params![source_person_id],
                    |r| Ok((r.get(0)?, r.get(1)?)),
                )
                .optional()?;
            let target: Option<Option<String>> = conn
                .query_row(
                    "SELECT status FROM persons WHERE person_id = ?1",
                    params![target_person_id],
                    |r| r.get(0),
                )
                .optional()?;

            let allowed = source.as_ref().and_then(|(_, s)| s.as_deref()) == Some("active")
                && target.as_ref().and_then(|s| s.as_deref()) == Some("active")
                && source_person_id != target_person_id;

            let (src_name, src_status) = source.unwrap_or((None, None));
            let mut items = vec![json!({
                "after_state": {
                    "display_name": src_name,
                    "person_id": source_person_id,
                    "status": "merged",
                },
                "before_state": {
                    "display_name": src_name,
                    "person_id": source_person_id,
                    "status": src_status,
                },
                "target_id": source_person_id,
                "target_type": "person",
            })];

            let mut stmt = conn.prepare(
                "SELECT subcluster_id FROM subclusters WHERE person_id = ?1 ORDER BY subcluster_id",
            )?;
            for sid in stmt
                .query_map(params![source_person_id], |r| r.get::<_, i64>(0))?
                .flatten()
            {
                items.push(json!({
                    "after_state": { "person_id": target_person_id },
                    "before_state": { "person_id": source_person_id },
                    "target_id": sid,
                    "target_type": "subcluster",
                }));
            }

            (
                allowed,
                json!({
                    "action": action_type,
                    "items": items,
                    "source": source_person_id,
                    "target": target_person_id,
                }),
            )
        } else {
            (
                false,
                json!({
                    "action": action_type,
                    "target_ids": target_ids,
                }),
            )
        };

        Ok(json!({
            "allowed": allowed,
            "previewJson": serde_json::to_string(&preview)?,
            "message": if allowed { "Ready to apply" } else { "Unsupported or invalid action" },
        }))
    }

    pub fn apply_composite_action(
        &self,
        action_type: &str,
        source_person_id: i64,
        target_person_id: i64,
        _target_ids: &[i64],
        request_id: &str,
    ) -> ApiResult<Value> {
        if action_type != "merge_persons" {
            return Err(ApiError::Validation(
                "Unsupported composite action".to_string(),
            ));
        }
        self.merge_persons(source_person_id, target_person_id, request_id)
    }

    pub fn run_gpu_benchmark(&self) -> ApiResult<Value> {
        let (backend, device_id) = {
            let conn = self.db.open()?;
            let cfg = ConfigStore::new(&conn);
            (cfg.gpu_backend(), cfg.gpu_device_id())
        };
        let engines = self.engine_cache.get(&backend, device_id)?;
        let (ips, active_backend, providers) = {
            let mut pair = lock_unpoisoned(&engines);
            let ips = pair.face.run_benchmark()?;
            (
                ips,
                pair.face.active_backend.clone(),
                pair.face.active_providers.clone(),
            )
        };
        let hw_name = detect_linux_hardware_name();
        let suffix = if providers.is_empty() {
            String::new()
        } else {
            format!(" ({})", providers.join(", "))
        };
        Ok(json!({
            "deviceName": format!("{hw_name}{suffix}"),
            "iterationsPerSecond": ips,
            "backendUsed": active_backend,
        }))
    }

    /// Decode an image (JPEG/PNG/WebP/TIFF/BMP/HEIC/HEIF) or video frame in Rust,
    /// scale preserving aspect ratio to `max_dim`, cache on disk (with LRU pruning), and return JPEG bytes.
    pub fn render_media_thumbnail(&self, raw_path: &str, max_dim: u32) -> ApiResult<Vec<u8>> {
        let clean = raw_path.trim();
        if clean.is_empty() {
            return Err(ApiError::Validation("path must not be empty".to_string()));
        }
        if !(16..=4096).contains(&max_dim) {
            return Err(ApiError::Validation(
                "maxDim must be between 16 and 4096".to_string(),
            ));
        }

        let (output_dir, preview_dir, watched_roots) = {
            let conn = self.db.open()?;
            let cfg = ConfigStore::new(&conn);
            let watched: Vec<PathBuf> = cfg
                .get("watched_folders")
                .unwrap_or_default()
                .split(',')
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(normalized_path)
                .collect();
            (
                normalized_path(cfg.output_dir()),
                normalized_path(cfg.staging_preview_dir()),
                watched,
            )
        };

        let path = PathBuf::from(clean);
        if is_forbidden_path(&path, &output_dir) {
            return Err(ApiError::Validation(
                "Cannot preview forbidden path".to_string(),
            ));
        }
        if !path.is_file() {
            return Err(ApiError::NotFound("Media file not found".to_string()));
        }

        let canonical = fs::canonicalize(&path).unwrap_or_else(|_| normalized_path(&path));
        if is_forbidden_path(&canonical, &output_dir) {
            return Err(ApiError::Validation(
                "Cannot preview forbidden path".to_string(),
            ));
        }
        if !is_supported_media_path(&canonical) && !is_any_video_path(&canonical) {
            return Err(ApiError::Validation(
                "Unsupported media file type".to_string(),
            ));
        }

        // Defense-in-depth scope check: only allow files inside managed library, preview cache,
        // watched folders, ~/.facevault, the DB directory, or registered DB media rows.
        let facevault_home = normalized_path(home_dir().join(".facevault"));
        let db_dir = self
            .db
            .path()
            .parent()
            .map(normalized_path)
            .unwrap_or_else(|| facevault_home.clone());
        let mut in_allowed_root = canonical.starts_with(&output_dir)
            || canonical.starts_with(&preview_dir)
            || canonical.starts_with(&facevault_home)
            || canonical.starts_with(&db_dir)
            || watched_roots.iter().any(|w| canonical.starts_with(w));
        if !in_allowed_root {
            let conn = self.db.open()?;
            in_allowed_root = conn
                .query_row(
                    "SELECT EXISTS(SELECT 1 FROM photos WHERE file_path = ?1)
                     OR EXISTS(SELECT 1 FROM photo_locations WHERE path = ?1)
                     OR EXISTS(SELECT 1 FROM staging_items WHERE preview_path = ?1)",
                    params![clean],
                    |r| r.get(0),
                )
                .unwrap_or(false);
        }
        if !in_allowed_root {
            return Err(ApiError::Validation(
                "Media path is outside managed FaceVault directories".to_string(),
            ));
        }

        let meta = fs::metadata(&canonical)?;
        let mtime_nanos = meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let cache_dir = self
            .db
            .path()
            .parent()
            .map(|p| p.join("thumb-cache"))
            .unwrap_or_else(|| home_dir().join(".facevault/thumb-cache"));

        let mut hasher = Sha256::new();
        hasher.update(canonical.to_string_lossy().as_bytes());
        hasher.update(format!("|{}|{}|{}", meta.len(), mtime_nanos, max_dim).as_bytes());
        let cache_key = hex::encode(hasher.finalize());
        let cache_path = cache_dir.join(format!("{cache_key}.jpg"));

        if let Ok(cached) = fs::read(&cache_path) {
            if !cached.is_empty() {
                return Ok(cached);
            }
        }

        let rgb = if is_any_video_path(&canonical) {
            extract_video_frame_at(&canonical, 0.5)
                .or_else(|| extract_video_frame_at(&canonical, 0.0))
        } else {
            decode_rgb_image(&canonical)
        }
        .ok_or_else(|| ApiError::Validation("Unable to decode media file".to_string()))?;

        let dyn_img = if rgb.width() > max_dim || rgb.height() > max_dim {
            image::DynamicImage::ImageRgb8(rgb).thumbnail(max_dim, max_dim)
        } else {
            image::DynamicImage::ImageRgb8(rgb)
        };

        let mut buf = Vec::new();
        let mut cursor = Cursor::new(&mut buf);
        let mut encoder = JpegEncoder::new_with_quality(&mut cursor, 88);
        encoder
            .encode_image(&dyn_img)
            .map_err(|e| ApiError::internal_msg(format!("JPEG encode failed: {e}")))?;

        if fs::create_dir_all(&cache_dir).is_ok() {
            let tmp_path = cache_dir.join(format!("{cache_key}.{}.tmp", uuid::Uuid::new_v4().simple()));
            if fs::write(&tmp_path, &buf).is_ok() {
                let _ = fs::rename(&tmp_path, &cache_path);
            }
            static PRUNE_TICK: std::sync::atomic::AtomicUsize =
                std::sync::atomic::AtomicUsize::new(0);
            if PRUNE_TICK
                .fetch_add(1, std::sync::atomic::Ordering::Relaxed)
                .is_multiple_of(64)
            {
                prune_thumb_cache(&cache_dir);
            }
        }

        Ok(buf)
    }

    pub fn start_scan(&self, paths: Vec<String>, force_reprocess: bool) -> ApiResult<Value> {
        self.reap_finished_work();
        let output_dir = {
            let conn = self.db.open()?;
            ConfigStore::new(&conn).output_dir()
        };
        for raw in &paths {
            if is_forbidden_path(raw, &output_dir) {
                return Err(ApiError::Validation(format!(
                    "Cannot scan forbidden path: {raw}"
                )));
            }
        }

        let op_id = {
            let mut active = lock_unpoisoned(&self.active_scan_id);
            let mut ops = lock_unpoisoned(&self.operations);
            if let Some(ref aid) = *active {
                if let Some(rec) = ops.get(aid) {
                    if rec.get("running").and_then(|v| v.as_bool()) == Some(true) {
                        return Err(ApiError::Validation(
                            "A scan is already running.".to_string(),
                        ));
                    }
                }
            }
            let op_id = uuid::Uuid::new_v4().to_string();
            let record = json!({
                "id": op_id,
                "kind": "scan",
                "running": true,
                "finished": false,
                "cancelled": false,
                "total": 0,
                "processed": 0,
                "ingested": 0,
                "skipped": 0,
                "moved": 0,
                "copied": 0,
                "unknown": 0,
                "no_face": 0,
                "noFace": 0,
                "errors": 0,
                "currentFile": "",
                "statusMessage": "Discovering files...",
                "fileLogs": [],
            });
            ops.insert(op_id.clone(), record.clone());
            *active = Some(op_id.clone());
            (op_id, record)
        };

        let cancel = Arc::new(AtomicBool::new(false));
        lock_unpoisoned(&self.cancel_flags).insert(op_id.0.clone(), cancel.clone());

        let db = self.db.clone();
        let engine_cache = self.engine_cache.clone();
        let ops = self.operations.clone();
        let active_scan = self.active_scan_id.clone();
        let op_id_bg = op_id.0.clone();

        let handle = thread::spawn(move || {
            run_scan_worker(
                db,
                engine_cache,
                ops,
                active_scan,
                op_id_bg,
                paths,
                force_reprocess,
                cancel,
            );
        });
        lock_unpoisoned(&self.worker_handles).push(handle);

        Ok(op_id.1)
    }

    pub fn start_refinement(
        &self,
        max_candidates: Option<usize>,
        request_id: Option<String>,
        since_unix: Option<f64>,
    ) -> ApiResult<Value> {
        self.reap_finished_work();
        let (op_id, record) = {
            let mut active = lock_unpoisoned(&self.active_refinement_id);
            let mut ops = lock_unpoisoned(&self.operations);
            if let Some(ref aid) = *active {
                if let Some(rec) = ops.get(aid) {
                    if rec.get("running").and_then(|v| v.as_bool()) == Some(true) {
                        return Err(ApiError::Validation(
                            "A refinement job is already running.".to_string(),
                        ));
                    }
                }
            }
            let op_id = uuid::Uuid::new_v4().to_string();
            let record = json!({
                "id": op_id,
                "kind": "refinement",
                "running": true,
                "finished": false,
                "cancelled": false,
                "total": 0,
                "processed": 0,
                "ingested": 0,
                "skipped": 0,
                "moved": 0,
                "copied": 0,
                "unknown": 0,
                "no_face": 0,
                "noFace": 0,
                "errors": 0,
                "currentFile": "",
                "statusMessage": "Discovering refinement candidates...",
            });
            ops.insert(op_id.clone(), record.clone());
            *active = Some(op_id.clone());
            (op_id, record)
        };
        let cancel = Arc::new(AtomicBool::new(false));
        lock_unpoisoned(&self.cancel_flags).insert(op_id.clone(), cancel.clone());

        let db = self.db.clone();
        let ops = self.operations.clone();
        let active_ref = self.active_refinement_id.clone();
        let op_id_bg = op_id.clone();
        let handle = thread::spawn(move || {
            if cancel.load(Ordering::SeqCst) {
                Self::update_operation(
                    &ops,
                    &op_id_bg,
                    json!({
                        "running": false,
                        "finished": true,
                        "cancelled": true,
                        "statusMessage": "Refinement cancelled.",
                    }),
                );
                let mut active = lock_unpoisoned(&active_ref);
                if active.as_deref() == Some(op_id_bg.as_str()) {
                    *active = None;
                }
                return;
            }
            let max_c = max_candidates.unwrap_or(5000).min(5000);
            let res = (|| -> ApiResult<(String, usize)> {
                let mut conn = db.open()?;
                run_refinement_job(&mut conn, max_c, request_id.as_deref(), since_unix)
            })();
            match res {
                Ok((job_id, total)) => {
                    let msg = if total == 0 {
                        "No refinement candidates found.".to_string()
                    } else {
                        format!("Refinement completed: {job_id}")
                    };
                    Self::update_operation(
                        &ops,
                        &op_id_bg,
                        json!({
                            "running": false,
                            "finished": true,
                            "total": total,
                            "processed": total,
                            "statusMessage": msg,
                        }),
                    );
                }
                Err(err) => {
                    crate::logging::log_error(&format!("Refinement failed: {err}"));
                    Self::update_operation(
                        &ops,
                        &op_id_bg,
                        json!({
                            "running": false,
                            "finished": true,
                            "errors": 1,
                            "statusMessage": "Refinement failed due to an error.",
                        }),
                    );
                }
            }
            let mut active = lock_unpoisoned(&active_ref);
            if active.as_deref() == Some(op_id_bg.as_str()) {
                *active = None;
            }
        });
        lock_unpoisoned(&self.worker_handles).push(handle);

        Ok(record)
    }

    pub fn get_operation(&self, op_id: &str) -> ApiResult<Value> {
        let ops = lock_unpoisoned(&self.operations);
        ops.get(op_id)
            .cloned()
            .ok_or_else(|| ApiError::NotFound("Operation not found".to_string()))
    }

    pub fn cancel_operation(&self, op_id: &str) -> ApiResult<Value> {
        let mut ops = lock_unpoisoned(&self.operations);
        let Some(rec) = ops.get_mut(op_id) else {
            return Err(ApiError::NotFound("Operation not found".to_string()));
        };
        let running = rec.get("running").and_then(|v| v.as_bool()).unwrap_or(false);
        let finished = rec.get("finished").and_then(|v| v.as_bool()).unwrap_or(false);
        if !running || finished {
            return Ok(json!({
                "success": false,
                "message": "Operation is not running.",
            }));
        }
        if let Some(flag) = lock_unpoisoned(&self.cancel_flags).get(op_id) {
            flag.store(true, Ordering::SeqCst);
        }
        if let Some(obj) = rec.as_object_mut() {
            obj.insert("cancelled".to_string(), json!(true));
        }
        Ok(json!({
            "success": true,
            "message": "Operation cancellation requested.",
        }))
    }

    pub fn shutdown(&self, wait_timeout: Duration) {
        {
            let mut ops = lock_unpoisoned(&self.operations);
            let flags = lock_unpoisoned(&self.cancel_flags);
            for (op_id, flag) in flags.iter() {
                if let Some(Value::Object(rec)) = ops.get_mut(op_id) {
                    if rec.get("running").and_then(|v| v.as_bool()) == Some(true) {
                        flag.store(true, Ordering::SeqCst);
                        rec.insert("cancelled".to_string(), json!(true));
                    }
                }
            }
        }
        let handles: Vec<JoinHandle<()>> = lock_unpoisoned(&self.worker_handles).drain(..).collect();
        let deadline = Instant::now() + wait_timeout;
        for handle in handles {
            if handle.is_finished() {
                let _ = handle.join();
                continue;
            }
            while !handle.is_finished() && Instant::now() < deadline {
                thread::sleep(Duration::from_millis(20));
            }
            if handle.is_finished() {
                let _ = handle.join();
            }
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn run_scan_worker(
    db: Database,
    engine_cache: Arc<InferenceEngineCache>,
    ops: Arc<Mutex<HashMap<String, Value>>>,
    active_scan: Arc<Mutex<Option<String>>>,
    op_id: String,
    paths: Vec<String>,
    force_reprocess: bool,
    cancel: Arc<AtomicBool>,
) {
    let mut processed = 0usize;
    let mut ingested = 0usize;
    let mut skipped = 0usize;
    let mut moved = 0usize;
    let mut copied = 0usize;
    let mut unknown = 0usize;
    let mut no_face = 0usize;
    let mut errors = 0usize;
    let mut file_logs: Vec<String> = Vec::new();

    let result: ApiResult<()> = (|| {
        let (exclude_paths, gpu_backend, gpu_device_id, scan_depth, output_dir) = {
            let conn = db.open()?;
            let cfg = ConfigStore::new(&conn);
            let output_dir = cfg.output_dir();
            let mut configured: HashSet<PathBuf> = cfg
                .get("exclude_folders")
                .unwrap_or_default()
                .split(',')
                .map(|s| s.trim())
                .filter(|s| !s.is_empty())
                .map(normalized_path)
                .collect();
            if force_reprocess {
                configured.insert(normalized_path(&output_dir).join("DoNot_Scan"));
            } else {
                for p in managed_scan_exclusions(&conn, &output_dir)? {
                    configured.insert(normalized_path(p));
                }
            }
            (
                configured.into_iter().collect::<Vec<_>>(),
                cfg.gpu_backend(),
                cfg.gpu_device_id(),
                parse_scan_depth(cfg.get("scan_depth").as_deref()),
                output_dir,
            )
        };

        let mut files_to_ingest = Vec::new();
        for raw in &paths {
            if cancel.load(Ordering::SeqCst) {
                break;
            }
            let p = PathBuf::from(raw);
            if is_excluded(&p, &exclude_paths) {
                continue;
            }
            if p.is_file() {
                if is_supported_media_path(&p) {
                    files_to_ingest.push(p);
                }
                continue;
            }
            if !p.is_dir() {
                continue;
            }
            let mut walker = WalkDir::new(&p)
                .follow_links(false)
                .sort_by_file_name()
                .into_iter();
            while let Some(entry_res) = walker.next() {
                if cancel.load(Ordering::SeqCst) {
                    break;
                }
                let Ok(entry) = entry_res else { continue };
                let ep = entry.path();
                if ep != p && is_excluded(ep, &exclude_paths) {
                    if entry.file_type().is_dir() {
                        walker.skip_current_dir();
                    }
                    continue;
                }
                if entry.file_type().is_dir() {
                    if let Some(max_d) = scan_depth {
                        if entry.depth() > max_d {
                            walker.skip_current_dir();
                            continue;
                        }
                    }
                    continue;
                }
                if entry.file_type().is_file() && is_supported_media_path(ep) {
                    files_to_ingest.push(ep.to_path_buf());
                    BackendApi::update_operation(
                        &ops,
                        &op_id,
                        json!({
                            "total": files_to_ingest.len(),
                            "currentFile": ep.file_name().and_then(|n| n.to_str()).unwrap_or(""),
                            "statusMessage": format!("Discovering files: {} found", files_to_ingest.len()),
                        }),
                    );
                }
            }
        }

        if cancel.load(Ordering::SeqCst) {
            BackendApi::update_operation(
                &ops,
                &op_id,
                json!({
                    "running": false,
                    "finished": true,
                    "cancelled": true,
                    "statusMessage": "Scan cancelled during discovery.",
                }),
            );
            return Ok(());
        }

        if force_reprocess {
            let conn = db.open()?;
            let mut unique = Vec::new();
            let mut seen_hashes = HashSet::new();
            for fp in files_to_ingest {
                if cancel.load(Ordering::SeqCst) {
                    break;
                }
                let Ok(fhash) = sha256_file(&fp) else {
                    unique.push(fp);
                    continue;
                };
                if !seen_hashes.insert(fhash.clone()) {
                    continue;
                }
                let canonical: Option<String> = conn
                    .query_row(
                        "SELECT path FROM photo_locations WHERE content_hash = ?1 AND role = 'canonical' LIMIT 1",
                        params![fhash],
                        |r| r.get(0),
                    )
                    .optional()
                    .ok()
                    .flatten();
                if let Some(cp) = canonical {
                    let cpath = PathBuf::from(&cp);
                    if cpath.is_file() {
                        unique.push(cpath);
                        continue;
                    }
                }
                unique.push(fp);
            }
            if cancel.load(Ordering::SeqCst) {
                BackendApi::update_operation(
                    &ops,
                    &op_id,
                    json!({
                        "running": false,
                        "finished": true,
                        "cancelled": true,
                        "statusMessage": "Scan cancelled during discovery.",
                    }),
                );
                return Ok(());
            }
            files_to_ingest = unique;
        }

        let total = files_to_ingest.len();
        if total == 0 {
            BackendApi::update_operation(
                &ops,
                &op_id,
                json!({
                    "running": false,
                    "finished": true,
                    "total": 0,
                    "statusMessage": "No images found.",
                }),
            );
            return Ok(());
        }

        BackendApi::update_operation(
            &ops,
            &op_id,
            json!({
                "total": total,
                "statusMessage": format!("Discovered {total} images."),
            }),
        );

        let engines = engine_cache.get(&gpu_backend, gpu_device_id)?;
        let batch_id = uuid::Uuid::new_v4().simple().to_string();
        // Reuse a single SQLite connection across the scan loop instead of reopening 2 connections per file
        let mut scan_conn = db.open()?;

        for fp in files_to_ingest {
            if cancel.load(Ordering::SeqCst) {
                BackendApi::update_operation(
                    &ops,
                    &op_id,
                    json!({
                        "running": false,
                        "finished": true,
                        "cancelled": true,
                        "total": total,
                        "processed": processed,
                        "ingested": ingested,
                        "skipped": skipped,
                        "moved": moved,
                        "copied": copied,
                        "unknown": unknown,
                        "no_face": no_face,
                        "noFace": no_face,
                        "errors": errors,
                        "statusMessage": "Scan cancelled.",
                    }),
                );
                return Ok(());
            }

            let mut file_result = "Error".to_string();
            let ingest_out =
                ingest_file(&mut scan_conn, &engines, &fp, Some(&batch_id), force_reprocess);

            match ingest_out {
                Ok(res) => match res.disposition {
                    IngestDisposition::Skipped => {
                        skipped += 1;
                        file_result = "Skipped".to_string();
                    }
                    IngestDisposition::Corrupt => {
                        errors += 1;
                        file_result = "Corrupt".to_string();
                    }
                    IngestDisposition::Ingested => {
                        ingested += 1;
                        file_result = "Ingested".to_string();
                        if res.photo_status.as_deref() == Some("active") {
                            if let Some(photo_id) = res.photo_id {
                                file_result = "Organization error".to_string();
                                let tx = scan_conn.transaction()?;
                                let mut alloc_svc =
                                    StagingAllocationService::new(&tx, Some(output_dir.clone()));
                                let alloc = alloc_svc.allocate_photo(photo_id, &[]);
                                let mut journal = alloc_svc.into_journal();
                                if alloc.primary_destination.is_none() || alloc.error.is_some() {
                                    let _ = tx.rollback();
                                    journal.rollback();
                                    errors += 1;
                                } else if tx.commit().is_ok() {
                                    if let Some(ref oid) = alloc.operation_id {
                                        journal.complete(&[oid.clone()]);
                                    }
                                    moved += 1;
                                    copied += alloc.copied_destinations.len();
                                    let mut names = Vec::new();
                                    if let Some(ref primary) = alloc.primary_destination {
                                        if let Some(n) =
                                            primary.parent().and_then(|p| p.file_name()).and_then(|s| s.to_str())
                                        {
                                            if n == "Unknown" {
                                                unknown += 1;
                                            } else if n == "No_Face" {
                                                no_face += 1;
                                            }
                                            names.push(n.to_string());
                                        }
                                    }
                                    for cdest in &alloc.copied_destinations {
                                        if let Some(n) =
                                            cdest.parent().and_then(|p| p.file_name()).and_then(|s| s.to_str())
                                        {
                                            if !names.iter().any(|x| x == n) {
                                                names.push(n.to_string());
                                            }
                                        }
                                    }
                                    if !names.is_empty() {
                                        file_result = names.join(", ");
                                    }
                                } else {
                                    journal.rollback();
                                    errors += 1;
                                }
                            }
                        }
                    }
                },
                Err(err) => {
                    crate::logging::log_error(&format!("Error ingesting {}: {err}", fp.display()));
                    errors += 1;
                }
            }

            processed += 1;
            let fname = fp.file_name().and_then(|s| s.to_str()).unwrap_or("");
            file_logs.push(format!("{fname} → {file_result}"));
            if file_logs.len() > 200 {
                let drain = file_logs.len() - 200;
                file_logs.drain(0..drain);
            }
            BackendApi::update_operation(
                &ops,
                &op_id,
                json!({
                    "total": total,
                    "processed": processed,
                    "ingested": ingested,
                    "skipped": skipped,
                    "moved": moved,
                    "copied": copied,
                    "unknown": unknown,
                    "no_face": no_face,
                    "noFace": no_face,
                    "errors": errors,
                    "currentFile": fname,
                    "statusMessage": format!("Ingesting file {processed}/{total}"),
                    "fileLogs": file_logs,
                }),
            );
        }

        BackendApi::update_operation(
            &ops,
            &op_id,
            json!({
                "running": false,
                "finished": true,
                "total": total,
                "processed": processed,
                "ingested": ingested,
                "skipped": skipped,
                "moved": moved,
                "copied": copied,
                "unknown": unknown,
                "no_face": no_face,
                "noFace": no_face,
                "errors": errors,
                "currentFile": "",
                "statusMessage": format!(
                    "Scan completed: {ingested} ingested, {moved} moved, {copied} copied, {unknown} unknown, {no_face} no face, {skipped} skipped, {errors} errors."
                ),
            }),
        );
        Ok(())
    })();

    if let Err(err) = result {
        crate::logging::log_error(&format!("Scan operation failed: {err}"));
        BackendApi::update_operation(
            &ops,
            &op_id,
            json!({
                "running": false,
                "finished": true,
                "copied": copied,
                "unknown": unknown,
                "no_face": no_face,
                "noFace": no_face,
                "errors": if errors == 0 { 1 } else { errors },
                "statusMessage": "Scan failed due to an error.",
            }),
        );
    }

    {
        let mut active = lock_unpoisoned(&active_scan);
        if active.as_deref() == Some(op_id.as_str()) {
            *active = None;
        }
    }
    BackendApi::update_operation(&ops, &op_id, json!({ "running": false }));
}

struct StagingRow {
    staging_id: i64,
    item_type: String,
    payload_json: String,
    created_at: String,
    photo_id: Option<i64>,
    representative_face_id: Option<i64>,
    subcluster_id: Option<i64>,
    preview_path: Option<String>,
    source_state: Option<String>,
    tags_json: Option<String>,
    review_state: Option<String>,
}

struct EventRow {
    event_id: i64,
    ts: String,
    event_type: String,
    actor: String,
    target_type: String,
    target_id: i64,
    before_state: String,
    after_state: String,
    trigger_reason: String,
    batch_id: String,
}

fn map_event_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<EventRow> {
    Ok(EventRow {
        event_id: r.get(0)?,
        ts: r.get(1)?,
        event_type: r.get(2)?,
        actor: r.get(3)?,
        target_type: r.get(4)?,
        target_id: r.get(5)?,
        before_state: r.get(6)?,
        after_state: r.get(7)?,
        trigger_reason: r.get(8)?,
        batch_id: r.get(9)?,
    })
}

fn format_hhmm(ts: &str) -> String {
    if let Some(idx) = ts.find('T').or_else(|| ts.find(' ')) {
        let rest = &ts[idx + 1..];
        if rest.len() >= 5 {
            return rest[..5].to_string();
        }
    }
    "00:00".to_string()
}

fn get_or_load_versioned_subs<'a>(
    conn: &Connection,
    cache: &'a mut HashMap<i64, Vec<(i64, i64, Vec<Vec<f32>>, f32)>>,
    mv_id: i64,
) -> &'a Vec<(i64, i64, Vec<Vec<f32>>, f32)> {
    let preset = ConfigStore::new(conn)
        .get("threshold_preset")
        .unwrap_or_else(|| "normal".to_string());
    cache.entry(mv_id).or_insert_with(|| {
        load_active_subclusters_with_exemplars(conn, Some(mv_id))
            .unwrap_or_default()
            .into_iter()
            .filter_map(|s| {
                let pid = s.person_id?;
                if s.exemplars.is_empty() {
                    return None;
                }
                let th = effective_accept_threshold(
                    s.member_count.max(s.exemplars.len()),
                    if s.intra_mean > 0.0 {
                        s.intra_mean
                    } else {
                        DEFAULT_THRESHOLD
                    },
                    s.intra_std,
                    1.5,
                    s.custom_threshold,
                    &preset,
                );
                Some((s.subcluster_id, pid, s.exemplars, th))
            })
            .collect()
    })
}

/// Consolidate duplicate `unidentified_group` and `uncertain_face` staging items belonging to the
/// same unknown person so the Staging Area shows one clean group per distinct identity.
fn consolidate_unidentified_staging(conn: &mut Connection) -> ApiResult<usize> {
    let max_exemplars = ConfigStore::new(conn).max_exemplars();
    let now = utc_now_str();
    let mut merged_total = 0usize;

    let tx = conn.transaction()?;

    // Step 1: Absorb open `uncertain_face` items whose candidate subcluster is an unidentified group
    // within cosine distance <= 0.44 directly into that unidentified group.
    let uncertain_rows: Vec<(i64, String, Option<i64>, Option<i64>)> = {
        let mut stmt = tx.prepare(
            "SELECT staging_id, payload_json, representative_face_id, subcluster_id
             FROM staging_items
             WHERE resolution IS NULL AND item_type = 'uncertain_face'",
        )?;
        stmt.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)))?
            .filter_map(Result::ok)
            .collect()
    };
    for (sid, payload_json, rep_fid, sub_col) in uncertain_rows {
        let payload: Value = serde_json::from_str(&payload_json).unwrap_or_else(|_| json!({}));
        let fid = rep_fid.or_else(|| payload.get("face_id").and_then(|v| v.as_i64()));
        let cand_sub = sub_col
            .or_else(|| payload.get("candidate_subcluster_id").and_then(|v| v.as_i64()));
        let dist = payload
            .get("distance")
            .and_then(|v| v.as_f64())
            .unwrap_or(1.0) as f32;
        let (Some(fid), Some(cand_sub)) = (fid, cand_sub) else {
            continue;
        };
        let is_unid: bool = tx
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM subclusters WHERE subcluster_id = ?1 AND person_id IS NULL AND status = 'unidentified')",
                params![cand_sub],
                |r| r.get(0),
            )
            .unwrap_or(false);
        if !is_unid || dist > 0.44 {
            continue;
        }
        tx.execute(
            "INSERT OR IGNORE INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
             VALUES (?1, ?2, ?3, 'auto', ?4)",
            params![cand_sub, fid, dist as f64, now],
        )?;
        tx.execute(
            "UPDATE staging_items SET resolution = ?1, resolved_at = ?2, review_state = 'resolved' WHERE staging_id = ?3",
            params![format!("merged_into_group:{cand_sub}"), now, sid],
        )?;
        merged_total += 1;
    }

    // Step 2: Load remaining open unidentified_group subclusters with centroids & photo_ids.
    struct UnidCluster {
        staging_id: i64,
        sub_id: i64,
        photo_id: Option<i64>,
        payload_json: String,
        centroid: Vec<f32>,
        absorbed: bool,
    }

    let mut groups: Vec<UnidCluster> = {
        let mut stmt = tx.prepare(
            "SELECT st.staging_id, st.subcluster_id, st.photo_id, st.payload_json, s.centroid_vector
             FROM staging_items st
             JOIN subclusters s ON s.subcluster_id = st.subcluster_id
             WHERE st.resolution IS NULL
               AND st.item_type = 'unidentified_group'
               AND s.person_id IS NULL
               AND s.status = 'unidentified'
               AND s.centroid_vector IS NOT NULL
             ORDER BY COALESCE(s.member_count, 0) DESC, st.subcluster_id ASC",
        )?;
        stmt.query_map([], |r| {
            let blob: Vec<u8> = r.get(4)?;
            Ok(UnidCluster {
                staging_id: r.get(0)?,
                sub_id: r.get(1)?,
                photo_id: r.get(2)?,
                payload_json: r.get(3)?,
                centroid: l2_normalize(&bytes_to_vec(&blob)),
                absorbed: false,
            })
        })?
        .filter_map(Result::ok)
        .filter(|g| !g.centroid.is_empty())
        .collect()
    };

    let mut dirty_targets: HashSet<usize> = HashSet::new();

    for i in 0..groups.len() {
        if groups[i].absorbed {
            continue;
        }
        for j in (i + 1)..groups.len() {
            if groups[j].absorbed {
                continue;
            }
            if groups[i].centroid.len() != groups[j].centroid.len() {
                continue;
            }
            let same_photo =
                groups[i].photo_id.is_some() && groups[i].photo_id == groups[j].photo_id;
            let merge_thresh = if same_photo { 0.52f32 } else { 0.42f32 };
            if cosine_distance(&groups[i].centroid, &groups[j].centroid) <= merge_thresh {
                let tgt_sub = groups[i].sub_id;
                let src_sub = groups[j].sub_id;
                let src_sid = groups[j].staging_id;

                tx.execute(
                    "INSERT OR IGNORE INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
                     SELECT ?1, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at
                     FROM subcluster_members WHERE subcluster_id = ?2",
                    params![tgt_sub, src_sub],
                )?;
                tx.execute(
                    "DELETE FROM subcluster_members WHERE subcluster_id = ?1",
                    params![src_sub],
                )?;
                tx.execute(
                    "UPDATE subclusters SET status = 'inactive', member_count = 0, updated_at = ?1 WHERE subcluster_id = ?2",
                    params![now, src_sub],
                )?;
                tx.execute(
                    "UPDATE staging_items SET resolution = ?1, resolved_at = ?2, review_state = 'resolved' WHERE staging_id = ?3",
                    params![format!("merged_into_group:{tgt_sub}"), now, src_sid],
                )?;

                groups[j].absorbed = true;
                dirty_targets.insert(i);
                merged_total += 1;
            }
        }
    }

    for idx in dirty_targets {
        let g = &groups[idx];
        let members: Vec<(i64, Vec<f32>)> = {
            let mut stmt = tx.prepare(
                "SELECT sm.face_id, e.vector
                 FROM subcluster_members sm
                 JOIN faces f ON f.face_id = sm.face_id
                 JOIN embeddings e ON e.embedding_id = f.embedding_id
                 WHERE sm.subcluster_id = ?1
                 ORDER BY sm.face_id ASC",
            )?;
            stmt.query_map(params![g.sub_id], |r| {
                let blob: Vec<u8> = r.get(1)?;
                Ok((r.get::<_, i64>(0)?, l2_normalize(&bytes_to_vec(&blob))))
            })?
            .filter_map(Result::ok)
            .filter(|(_, v)| !v.is_empty())
            .collect()
        };
        if members.is_empty() {
            continue;
        }
        let mcount = members.len() as i64;
        let step = (members.len() / max_exemplars.max(1)).max(1);
        let ex_ids: Vec<i64> = members
            .iter()
            .step_by(step)
            .take(max_exemplars.max(1))
            .map(|(fid, _)| *fid)
            .collect();
        let vecs: Vec<Vec<f32>> = members.into_iter().map(|(_, v)| v).collect();
        let (imean, istd) = pairwise_stats(&vecs);
        let centroid = mean_normalized_vector(&vecs)
            .map(|v| vec_to_bytes(&v))
            .unwrap_or_default();
        let ex_json = serde_json::to_string(&ex_ids)?;
        tx.execute(
            "UPDATE subclusters SET exemplar_face_ids = ?1, centroid_vector = ?2, member_count = ?3, intra_mean = ?4, intra_std = ?5, updated_at = ?6 WHERE subcluster_id = ?7",
            params![ex_json, centroid, mcount, imean as f64, istd as f64, now, g.sub_id],
        )?;
        let mut pval: Value = serde_json::from_str(&g.payload_json).unwrap_or_else(|_| json!({}));
        if let Some(obj) = pval.as_object_mut() {
            obj.insert("member_count".to_string(), json!(mcount));
        }
        tx.execute(
            "UPDATE staging_items SET payload_json = ?1 WHERE staging_id = ?2",
            params![serde_json::to_string(&pval)?, g.staging_id],
        )?;
    }

    tx.commit()?;
    Ok(merged_total)
}

/// Regenerate previews for open video staging items that do not yet have a `frame_timestamp`,
/// locating the exact frame containing the representative face and zooming onto its bounding box.
fn refresh_video_staging_previews(
    conn: &Connection,
    engine_cache: &InferenceEngineCache,
) -> ApiResult<usize> {
    let rows: Vec<(i64, String, String)> = {
        let mut stmt = conn.prepare(
            "SELECT st.staging_id, st.payload_json, COALESCE(p.file_path, '')
             FROM staging_items st
             JOIN photos p ON p.photo_id = st.photo_id
             WHERE st.resolution IS NULL",
        )?;
        stmt.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))?
            .filter_map(Result::ok)
            .collect()
    };

    let svc = StagingMediaService::new(conn);
    let mut updated = 0usize;
    for (sid, payload_json, file_path) in rows {
        if !is_any_video_path(Path::new(&file_path)) {
            continue;
        }
        let pval: Value = serde_json::from_str(&payload_json).unwrap_or_else(|_| json!({}));
        if pval.get("frame_timestamp").and_then(|v| v.as_f64()).is_some() {
            continue;
        }
        if svc
            .ensure_preview_with_engines(sid, Some(engine_cache), true)
            .is_some()
        {
            updated += 1;
        }
    }
    Ok(updated)
}

fn prune_thumb_cache(cache_dir: &Path) {
    let Ok(entries) = fs::read_dir(cache_dir) else {
        return;
    };
    let mut files: Vec<(PathBuf, u64, u128)> = Vec::new();
    let mut total_bytes = 0u64;
    for entry in entries.flatten() {
        let p = entry.path();
        if !p.is_file() {
            continue;
        }
        if let Ok(meta) = entry.metadata() {
            let len = meta.len();
            let mtime = meta
                .modified()
                .ok()
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|d| d.as_nanos())
                .unwrap_or(0);
            total_bytes = total_bytes.saturating_add(len);
            files.push((p, len, mtime));
        }
    }
    if files.len() <= MAX_THUMB_CACHE_FILES && total_bytes <= MAX_THUMB_CACHE_BYTES {
        return;
    }
    // Evict oldest thumbnails first until well under both thresholds (80% target)
    files.sort_by_key(|(_, _, mtime)| *mtime);
    let target_files = (MAX_THUMB_CACHE_FILES * 4) / 5;
    let target_bytes = (MAX_THUMB_CACHE_BYTES * 4) / 5;
    let mut remaining_files = files.len();
    for (path, len, _) in files {
        if remaining_files <= target_files && total_bytes <= target_bytes {
            break;
        }
        if fs::remove_file(&path).is_ok() {
            remaining_files = remaining_files.saturating_sub(1);
            total_bytes = total_bytes.saturating_sub(len);
        }
    }
}

fn active_person_names(conn: &Connection, exclude_id: Option<i64>) -> ApiResult<Vec<String>> {
    let mut names = Vec::new();
    let mut stmt = conn.prepare(
        "SELECT person_id, display_name FROM persons WHERE COALESCE(status, '') != 'merged' AND display_name IS NOT NULL",
    )?;
    for row in stmt.query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)))? {
        let (pid, nm) = row?;
        if exclude_id != Some(pid) && !nm.is_empty() {
            names.push(nm);
        }
    }
    Ok(names)
}

fn cleanup_copied_sample(path: Option<&Path>) {
    let Some(p) = path else { return };
    let _ = fs::remove_file(p);
    let mut parent = p.parent();
    for _ in 0..3 {
        let Some(dir) = parent else { break };
        if !dir.exists() {
            break;
        }
        let is_empty = fs::read_dir(dir)
            .map(|mut it| it.next().is_none())
            .unwrap_or(false);
        if !is_empty {
            break;
        }
        let _ = fs::remove_dir(dir);
        parent = dir.parent();
    }
}

fn is_excluded(path: &Path, exclude_paths: &[PathBuf]) -> bool {
    let norm = normalized_path(path);
    exclude_paths
        .iter()
        .any(|ex| norm == *ex || norm.starts_with(ex))
}

fn path_sort_key(p: &str) -> (u8, u8) {
    if p.is_empty() {
        return (3, 0);
    }
    let pb = Path::new(p);
    let exists = pb.is_file();
    let is_vid = is_any_video_path(pb);
    match (exists, is_vid) {
        (true, false) => (0, 0),
        (true, true) => (1, 0),
        (false, false) => (2, 0),
        (false, true) => (2, 1),
    }
}

fn parse_staging_tags(tags_json: Option<&str>) -> Vec<String> {
    tags_json
        .and_then(|s| serde_json::from_str::<Vec<Value>>(s).ok())
        .map(|arr| {
            arr.into_iter()
                .map(|v| match v {
                    Value::String(s) => s,
                    other => other.to_string(),
                })
                .collect()
        })
        .unwrap_or_default()
}

fn matches_staging_tags(tags_json: Option<&str>, requested: &HashSet<&str>, mode: &str) -> bool {
    let tags = parse_staging_tags(tags_json);
    let tag_set: HashSet<&str> = tags.iter().map(String::as_str).collect();
    if mode == "any" {
        requested.iter().any(|t| tag_set.contains(t))
    } else {
        requested.iter().all(|t| tag_set.contains(t))
    }
}

fn build_staging_display_payload(conn: &Connection, item: &StagingRow) -> Value {
    let Ok(mut payload) = serde_json::from_str::<Value>(&item.payload_json) else {
        return json!({
            "review_reason": "invalid_payload",
            "preview_path": "",
            "preview_unavailable": true,
        });
    };
    if !payload.is_object() {
        payload = json!({});
    }

    let mut face_id = payload.get("face_id").and_then(|v| v.as_i64());
    if face_id.is_none() && item.item_type == "suggested_split" {
        face_id = payload
            .get("proposed_clusters")
            .and_then(|v| v.as_array())
            .and_then(|g| g.first())
            .and_then(|v| v.as_array())
            .and_then(|arr| arr.first())
            .and_then(|v| v.as_i64());
    }
    if face_id.is_none() && item.item_type == "bulk_import_onboarding" {
        face_id = payload
            .get("face_ids")
            .and_then(|v| v.as_array())
            .and_then(|arr| arr.first())
            .and_then(|v| v.as_i64());
    }
    if face_id.is_none() {
        face_id = item.representative_face_id;
    }
    if face_id.is_none() {
        if let Some(sub_id) = item
            .subcluster_id
            .or_else(|| payload.get("subcluster_id").and_then(|v| v.as_i64()))
        {
            face_id = conn
                .query_row(
                    "SELECT face_id FROM subcluster_members WHERE subcluster_id = ?1 LIMIT 1",
                    params![sub_id],
                    |r| r.get(0),
                )
                .optional()
                .ok()
                .flatten();
        }
    }

    let face_row: Option<(Option<i64>, Option<f64>, Option<f64>, Option<f64>, Option<f64>)> = face_id
        .and_then(|fid| {
            conn.query_row(
                "SELECT photo_id, bbox_x, bbox_y, bbox_w, bbox_h FROM faces WHERE face_id = ?1",
                params![fid],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?)),
            )
            .optional()
            .ok()
            .flatten()
        });

    let mut photo_id = face_row
        .as_ref()
        .and_then(|f| f.0)
        .or(item.photo_id)
        .or_else(|| payload.get("photo_id").and_then(|v| v.as_i64()));

    if photo_id.is_none() && item.item_type == "suggested_person_merge" {
        for key in ["person_id_1", "person_id_2"] {
            if let Some(pid) = payload.get(key).and_then(|v| v.as_i64()) {
                photo_id = conn
                    .query_row(
                        "SELECT f.photo_id
                         FROM subclusters s
                         JOIN subcluster_members sm ON sm.subcluster_id = s.subcluster_id
                         JOIN faces f ON f.face_id = sm.face_id
                         WHERE s.person_id = ?1 AND s.status = 'active' AND f.photo_id IS NOT NULL
                         LIMIT 1",
                        params![pid],
                        |r| r.get(0),
                    )
                    .optional()
                    .ok()
                    .flatten();
                if photo_id.is_some() {
                    break;
                }
            }
        }
    }

    let mut original_path = String::new();
    let mut is_video = false;
    if let Some(pid) = photo_id {
        if let Ok(Some(mut fp)) = conn
            .query_row(
                "SELECT file_path FROM photos WHERE photo_id = ?1",
                params![pid],
                |r| r.get::<_, String>(0),
            )
            .optional()
        {
            if !Path::new(&fp).is_file() {
                if let Ok(mut stmt) =
                    conn.prepare("SELECT path FROM photo_locations WHERE photo_id = ?1")
                {
                    if let Ok(rows) = stmt.query_map(params![pid], |r| r.get::<_, String>(0)) {
                        for loc in rows.flatten() {
                            if Path::new(&loc).is_file() {
                                fp = loc.clone();
                                let _ = conn.execute(
                                    "UPDATE photos SET file_path = ?1 WHERE photo_id = ?2",
                                    params![loc, pid],
                                );
                                break;
                            }
                        }
                    }
                }
            }
            is_video = is_any_video_path(Path::new(&fp));
            original_path = fp;
        }
    }

    let mut preview_path = String::new();
    if let Some(ref existing_prev) = item.preview_path {
        let p = Path::new(existing_prev);
        if p.is_file() && !is_any_video_path(p) {
            preview_path = existing_prev.clone();
        }
    }
    if preview_path.is_empty() {
        if let Some(gen_p) = StagingMediaService::new(conn).ensure_preview(item.staging_id) {
            if gen_p.is_file() {
                preview_path = gen_p.to_string_lossy().into_owned();
            }
        }
    }
    if preview_path.is_empty() && !original_path.is_empty() {
        let p = Path::new(&original_path);
        if p.is_file() && !is_any_video_path(p) {
            preview_path = original_path.clone();
        }
    }

    let preview_unavailable = preview_path.is_empty() || !Path::new(&preview_path).is_file();
    if let Some(obj) = payload.as_object_mut() {
        obj.insert("original_path".to_string(), json!(original_path));
        obj.insert("is_video".to_string(), json!(is_video));
        if let Some((_, Some(bx), Some(by), Some(bw), Some(bh))) = face_row {
            obj.insert("face_bbox".to_string(), json!([bx, by, bw, bh]));
        }
        obj.insert("preview_path".to_string(), json!(preview_path));
        obj.insert("preview_unavailable".to_string(), json!(preview_unavailable));
        if item.item_type == "uncertain_face" && !obj.contains_key("review_reason") {
            let reason = if obj.get("quality_score").is_some() {
                "low_quality_face"
            } else {
                "ambiguous_identity_match"
            };
            obj.insert("review_reason".to_string(), json!(reason));
        }
        if item.item_type == "unidentified_group" {
            let sub_id = item
                .subcluster_id
                .or_else(|| obj.get("subcluster_id").and_then(|v| v.as_i64()));
            if let Some(sid) = sub_id {
                if let Ok(Some(mc)) = conn
                    .query_row(
                        "SELECT COALESCE(member_count, 0) FROM subclusters WHERE subcluster_id = ?1",
                        params![sid],
                        |r| r.get::<_, i64>(0),
                    )
                    .optional()
                {
                    obj.insert("member_count".to_string(), json!(mc));
                }
            }
        }
    }
    payload
}

fn delete_staging_preview(conn: &Connection, staging_id: i64, preview_path: Option<&str>) {
    if let Some(pp) = preview_path {
        let preview_dir = normalized_path(ConfigStore::new(conn).staging_preview_dir());
        let p = normalized_path(pp);
        if p.starts_with(&preview_dir) {
            let _ = fs::remove_file(&p);
        }
    }
    let _ = conn.execute(
        "UPDATE staging_items SET preview_path = NULL WHERE staging_id = ?1",
        params![staging_id],
    );
}

fn resolve_person_from_resolution(conn: &Connection, resolution: &str) -> ApiResult<Option<i64>> {
    if let Some(rest) = resolution.strip_prefix("create:") {
        let name = rest.trim();
        if name.is_empty() {
            return Err(ApiError::Validation("A person name is required".to_string()));
        }
        if let Some(pid) = conn
            .query_row(
                "SELECT person_id FROM persons WHERE display_name = ?1 AND status = 'active' LIMIT 1",
                params![name],
                |r| r.get::<_, i64>(0),
            )
            .optional()?
        {
            return Ok(Some(pid));
        }
        let now = utc_now_str();
        conn.execute(
            "INSERT INTO persons (display_name, status, created_at) VALUES (?1, 'active', ?2)",
            params![name, now],
        )?;
        return Ok(Some(conn.last_insert_rowid()));
    }
    if let Some(rest) = resolution.strip_prefix("assign:") {
        let pid: i64 = rest
            .parse()
            .map_err(|_| ApiError::Validation("Target person not found".to_string()))?;
        let active: bool = conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM persons WHERE person_id = ?1 AND status = 'active')",
            params![pid],
            |r| r.get(0),
        )?;
        if !active {
            return Err(ApiError::Validation("Target person not found".to_string()));
        }
        return Ok(Some(pid));
    }
    Ok(None)
}

fn apply_suggested_split(
    conn: &Connection,
    staging_id: i64,
    payload: &Value,
    resolution: &str,
) -> ApiResult<()> {
    let req: Value = serde_json::from_str(&resolution[6..])
        .map_err(|_| ApiError::Validation("Invalid split request JSON".to_string()))?;
    let groups = payload
        .get("proposed_clusters")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let destinations = req
        .get("destinations")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    if groups.len() != 2 || destinations.len() != 2 {
        return Err(ApiError::Validation(
            "A split requires exactly two proposed groups and destinations".to_string(),
        ));
    }
    let Some(source_sub_id) = payload.get("source_subcluster_id").and_then(|v| v.as_i64()) else {
        return Err(ApiError::Validation(
            "Source subcluster not found".to_string(),
        ));
    };
    let source_exists: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM subclusters WHERE subcluster_id = ?1)",
        params![source_sub_id],
        |r| r.get(0),
    )?;
    if !source_exists {
        return Err(ApiError::Validation(
            "Source subcluster not found".to_string(),
        ));
    }

    let now = utc_now_str();
    for (group_val, dest) in groups.iter().zip(destinations.iter()) {
        let dest_type = dest.get("type").and_then(|v| v.as_str()).unwrap_or("");
        let pid = match dest_type {
            "existing" => {
                let pid = dest.get("person_id").and_then(|v| v.as_i64()).unwrap_or(0);
                let ok: bool = conn.query_row(
                    "SELECT EXISTS(SELECT 1 FROM persons WHERE person_id = ?1 AND status = 'active')",
                    params![pid],
                    |r| r.get(0),
                )?;
                if !ok {
                    return Err(ApiError::Validation(
                        "Split target person not found".to_string(),
                    ));
                }
                pid
            }
            "new" => {
                let name = dest
                    .get("name")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .trim();
                if name.is_empty() {
                    return Err(ApiError::Validation(
                        "A name is required for a new split person".to_string(),
                    ));
                }
                if let Some(existing_pid) = conn
                    .query_row(
                        "SELECT person_id FROM persons WHERE display_name = ?1 AND status = 'active' LIMIT 1",
                        params![name],
                        |r| r.get::<_, i64>(0),
                    )
                    .optional()?
                {
                    existing_pid
                } else {
                    conn.execute(
                        "INSERT INTO persons (display_name, status, created_at) VALUES (?1, 'active', ?2)",
                        params![name, now],
                    )?;
                    conn.last_insert_rowid()
                }
            }
            _ => {
                return Err(ApiError::Validation(
                    "Invalid split destination".to_string(),
                ));
            }
        };

        let fids: Vec<i64> = group_val
            .as_array()
            .map(|a| a.iter().filter_map(|v| v.as_i64()).collect())
            .unwrap_or_default();
        if fids.is_empty() {
            return Err(ApiError::Validation(
                "Split faces must have embeddings".to_string(),
            ));
        }

        let mut vecs = Vec::new();
        for &fid in &fids {
            let blob: Option<Vec<u8>> = conn
                .query_row(
                    "SELECT e.vector FROM faces f JOIN embeddings e ON e.embedding_id = f.embedding_id WHERE f.face_id = ?1",
                    params![fid],
                    |r| r.get(0),
                )
                .optional()?;
            let Some(blob) = blob else {
                return Err(ApiError::Validation(
                    "Split faces must have embeddings".to_string(),
                ));
            };
            vecs.push(bytes_to_vec(&blob));
        }

        let centroid = mean_normalized_vector(&vecs).map(|v| vec_to_bytes(&v));
        let ex_ids: Vec<i64> = fids.iter().copied().take(8).collect();
        conn.execute(
            "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, intra_mean, intra_std, status, created_at, updated_at)
             VALUES (?1, ?2, ?3, ?4, 0.0, 0.0, 'active', ?5, ?5)",
            params![pid, serde_json::to_string(&ex_ids)?, centroid, fids.len() as i64, now],
        )?;
        let target_sub_id = conn.last_insert_rowid();
        conn.execute(
            "UPDATE persons SET primary_subcluster_id = COALESCE(primary_subcluster_id, ?1) WHERE person_id = ?2",
            params![target_sub_id, pid],
        )?;
        for fid in fids {
            conn.execute(
                "DELETE FROM subcluster_members WHERE subcluster_id = ?1 AND face_id = ?2",
                params![source_sub_id, fid],
            )?;
            conn.execute(
                "INSERT OR IGNORE INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
                 VALUES (?1, ?2, 0.0, 'manual_split', ?3)",
                params![target_sub_id, fid, now],
            )?;
        }
    }

    let remaining: i64 = conn.query_row(
        "SELECT COUNT(*) FROM subcluster_members WHERE subcluster_id = ?1",
        params![source_sub_id],
        |r| r.get(0),
    )?;
    let new_status = if remaining == 0 { "inactive" } else { "active" };
    conn.execute(
        "UPDATE subclusters SET member_count = ?1, status = ?2, updated_at = ?3 WHERE subcluster_id = ?4",
        params![remaining, new_status, now, source_sub_id],
    )?;

    let mut updated_payload = payload.clone();
    if let Some(obj) = updated_payload.as_object_mut() {
        obj.insert("split_applied".to_string(), json!(true));
    }
    conn.execute(
        "UPDATE staging_items SET payload_json = ?1 WHERE staging_id = ?2",
        params![serde_json::to_string(&updated_payload)?, staging_id],
    )?;
    Ok(())
}

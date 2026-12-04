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

mod settings;
mod persons;
mod staging;
mod events;
mod media;
mod scan;

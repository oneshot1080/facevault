#![allow(unused_imports)]

use super::*;

impl BackendApi {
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

}

#[allow(clippy::too_many_arguments)]
pub(super) fn run_scan_worker(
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

pub(super) fn is_excluded(path: &Path, exclude_paths: &[PathBuf]) -> bool {
    let norm = normalized_path(path);
    exclude_paths
        .iter()
        .any(|ex| norm == *ex || norm.starts_with(ex))
}

pub(super) fn path_sort_key(p: &str) -> (u8, u8) {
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

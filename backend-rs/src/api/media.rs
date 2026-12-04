#![allow(unused_imports)]

use super::*;

impl BackendApi {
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

}

/// Regenerate previews for open video staging items that do not yet have a `frame_timestamp`,
/// locating the exact frame containing the representative face and zooming onto its bounding box.
pub(super) fn refresh_video_staging_previews(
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

pub(super) fn prune_thumb_cache(cache_dir: &Path) {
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

pub(super) fn cleanup_copied_sample(path: Option<&Path>) {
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

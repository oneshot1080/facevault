use std::fs;
use std::path::{Path, PathBuf};

use image::DynamicImage;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use walkdir::WalkDir;

use crate::config::{is_any_video_path, normalized_path, ConfigStore};
use crate::db::add_event_log;
use crate::engine::{
    decode_rgb_image, extract_video_frame_at, lock_unpoisoned, probe_video_duration,
    InferenceEngineCache,
};
use crate::library_paths::{is_forbidden_path, sha256_file};
use crate::math::{bytes_to_vec, calculate_quality_score, cosine_distance};

pub struct SourceResolution {
    pub state: String,
    pub path: Option<PathBuf>,
}

pub struct ReplacementCheck {
    pub accepted: bool,
    pub confirmation_required: bool,
    pub distance: f32,
}

pub struct StagingMediaService<'a> {
    conn: &'a Connection,
}

impl<'a> StagingMediaService<'a> {
    pub fn new(conn: &'a Connection) -> Self {
        Self { conn }
    }

    pub fn ensure_preview(&self, staging_id: i64) -> Option<PathBuf> {
        self.ensure_preview_with_engines(staging_id, None, false)
    }

    pub fn ensure_preview_with_engines(
        &self,
        staging_id: i64,
        engine_cache: Option<&InferenceEngineCache>,
        force_regenerate: bool,
    ) -> Option<PathBuf> {
        let cfg = ConfigStore::new(self.conn);
        let preview_dir = normalized_path(cfg.staging_preview_dir());

        let existing_preview: Option<String> = self
            .conn
            .query_row(
                "SELECT preview_path FROM staging_items WHERE staging_id = ?1",
                params![staging_id],
                |r| r.get(0),
            )
            .optional()
            .ok()
            .flatten()
            .flatten();

        if !force_regenerate {
            if let Some(ref existing) = existing_preview {
                let p = normalized_path(existing);
                if p.is_file() && p.starts_with(&preview_dir) {
                    return Some(p);
                }
            }
        }

        let source = self.resolve_source(staging_id);
        let source_path = source.path?;
        let preview_path = preview_dir.join(staging_id.to_string()).join("preview.jpg");
        if let Some(parent) = preview_path.parent() {
            let _ = fs::create_dir_all(parent);
        }

        let mut detected_bbox: Option<[f32; 4]> = None;
        let mut img = if is_any_video_path(&source_path) {
            if let Some(ts) = self.frame_timestamp(staging_id) {
                extract_video_frame_at(&source_path, ts)
                    .or_else(|| extract_video_frame_at(&source_path, 0.5))
                    .or_else(|| extract_video_frame_at(&source_path, 0.0))?
            } else if let Some(cache) = engine_cache {
                self.find_best_video_face_frame(staging_id, &source_path, cache, &mut detected_bbox)
                    .or_else(|| extract_video_frame_at(&source_path, 0.5))
                    .or_else(|| extract_video_frame_at(&source_path, 0.0))?
            } else {
                extract_video_frame_at(&source_path, 0.5)
                    .or_else(|| extract_video_frame_at(&source_path, 0.0))?
            }
        } else {
            decode_rgb_image(&source_path)?
        };

        if let Some(bbox) = detected_bbox.or_else(|| self.face_bbox(staging_id)) {
            let (w, h) = (img.width() as f32, img.height() as f32);
            let (bx, by, bw, bh) = if bbox.iter().copied().fold(0.0f32, f32::max) <= 1.0 {
                (bbox[0] * w, bbox[1] * h, bbox[2] * w, bbox[3] * h)
            } else {
                (bbox[0], bbox[1], bbox[2], bbox[3])
            };
            let mx = bw * 0.45;
            let my = bh * 0.45;
            let left = (bx - mx).max(0.0) as u32;
            let top = (by - my).max(0.0) as u32;
            let right = ((bx + bw + mx).min(w) as u32).min(img.width());
            let bottom = ((by + bh + my).min(h) as u32).min(img.height());
            if right > left && bottom > top {
                img = image::imageops::crop_imm(&img, left, top, right - left, bottom - top)
                    .to_image();
            }
        }

        let dyn_img = if img.width() > 512 || img.height() > 512 {
            DynamicImage::ImageRgb8(img).thumbnail(512, 512)
        } else {
            DynamicImage::ImageRgb8(img)
        };
        dyn_img.save_with_format(&preview_path, image::ImageFormat::Jpeg).ok()?;

        let resolved = normalized_path(&preview_path);
        let _ = self.conn.execute(
            "UPDATE staging_items SET preview_path = ?1 WHERE staging_id = ?2",
            params![resolved.to_string_lossy().as_ref(), staging_id],
        );
        let _ = add_event_log(
            self.conn,
            "staging_preview_generated",
            "system",
            "staging_item",
            staging_id,
            &json!({"reason": "staging_media_service"}),
            None,
            Some(&json!({"preview_path": resolved.to_string_lossy()})),
            None,
        );
        Some(resolved)
    }

    pub fn resolve_source(&self, staging_id: i64) -> SourceResolution {
        let Some((photo_id, file_path, file_hash)) = self.photo_info(staging_id) else {
            let _ = self.conn.execute(
                "UPDATE staging_items SET source_state = 'missing' WHERE staging_id = ?1",
                params![staging_id],
            );
            return SourceResolution {
                state: "missing".to_string(),
                path: None,
            };
        };

        let cur = PathBuf::from(&file_path);
        if cur.is_file() {
            let _ = self.conn.execute(
                "UPDATE staging_items SET source_state = 'available' WHERE staging_id = ?1",
                params![staging_id],
            );
            return SourceResolution {
                state: "available".to_string(),
                path: Some(normalized_path(cur)),
            };
        }

        if let Ok(mut stmt) = self
            .conn
            .prepare("SELECT path FROM photo_locations WHERE photo_id = ?1")
        {
            if let Ok(rows) = stmt.query_map(params![photo_id], |r| r.get::<_, String>(0)) {
                for loc_p in rows.flatten() {
                    let p = PathBuf::from(&loc_p);
                    if p.is_file() {
                        let norm = normalized_path(p);
                        let _ = self.conn.execute(
                            "UPDATE photos SET file_path = ?1 WHERE photo_id = ?2",
                            params![norm.to_string_lossy().as_ref(), photo_id],
                        );
                        let _ = self.conn.execute(
                            "UPDATE staging_items SET source_state = 'available' WHERE staging_id = ?1",
                            params![staging_id],
                        );
                        return SourceResolution {
                            state: "available".to_string(),
                            path: Some(norm),
                        };
                    }
                }
            }
        }

        let cfg = ConfigStore::new(self.conn);
        if let Some(relinked) =
            find_managed_hash(&cfg.output_dir(), &cfg.staging_preview_dir(), &file_hash)
        {
            let _ = self.conn.execute(
                "UPDATE photos SET file_path = ?1 WHERE photo_id = ?2",
                params![relinked.to_string_lossy().as_ref(), photo_id],
            );
            let _ = self.conn.execute(
                "UPDATE staging_items SET source_state = 'relinked' WHERE staging_id = ?1",
                params![staging_id],
            );
            let _ = add_event_log(
                self.conn,
                "staging_source_relinked",
                "system",
                "staging_item",
                staging_id,
                &json!({"reason": "staging_media_service"}),
                None,
                Some(&json!({"path": relinked.to_string_lossy()})),
                None,
            );
            return SourceResolution {
                state: "relinked".to_string(),
                path: Some(relinked),
            };
        }

        let _ = self.conn.execute(
            "UPDATE staging_items SET source_state = 'missing' WHERE staging_id = ?1",
            params![staging_id],
        );
        SourceResolution {
            state: "missing".to_string(),
            path: None,
        }
    }

    pub fn check_replacement(
        &self,
        staging_id: i64,
        replacement_path: &Path,
        engine_cache: &InferenceEngineCache,
    ) -> ReplacementCheck {
        if !replacement_path.is_file() || self.photo_info(staging_id).is_none() {
            return ReplacementCheck {
                accepted: false,
                confirmation_required: false,
                distance: 1.0,
            };
        }
        let Some(orig_vec) = self.representative_embedding(staging_id) else {
            return ReplacementCheck {
                accepted: false,
                confirmation_required: false,
                distance: 1.0,
            };
        };

        let cfg = ConfigStore::new(self.conn);
        let Ok(engines) = engine_cache.get(&cfg.gpu_backend(), cfg.gpu_device_id()) else {
            return ReplacementCheck {
                accepted: false,
                confirmation_required: false,
                distance: 1.0,
            };
        };
        let cand_vec = {
            let mut pair = crate::engine::lock_unpoisoned(&engines);
            match pair.face.analyze_image_primary(replacement_path) {
                Ok(Some(f)) => f.embedding,
                _ => None,
            }
        };
        let Some(cand_vec) = cand_vec else {
            return ReplacementCheck {
                accepted: false,
                confirmation_required: false,
                distance: 1.0,
            };
        };

        let distance = cosine_distance(&orig_vec, &cand_vec);
        if distance <= 0.30 {
            ReplacementCheck {
                accepted: true,
                confirmation_required: false,
                distance,
            }
        } else if distance <= 0.40 {
            ReplacementCheck {
                accepted: false,
                confirmation_required: true,
                distance,
            }
        } else {
            ReplacementCheck {
                accepted: false,
                confirmation_required: false,
                distance,
            }
        }
    }

    pub fn attach_replacement(
        &self,
        staging_id: i64,
        replacement_path: &Path,
        confirmed: bool,
        engine_cache: &InferenceEngineCache,
    ) -> SourceResolution {
        let check = self.check_replacement(staging_id, replacement_path, engine_cache);
        if !replacement_path.is_file()
            || (!check.accepted && !(check.confirmation_required && confirmed))
        {
            return SourceResolution {
                state: "replacement_rejected".to_string(),
                path: None,
            };
        }

        let resolved = normalized_path(replacement_path);
        let payload_str: String = self
            .conn
            .query_row(
                "SELECT payload_json FROM staging_items WHERE staging_id = ?1",
                params![staging_id],
                |r| r.get(0),
            )
            .unwrap_or_else(|_| "{}".to_string());
        let mut payload: Value =
            serde_json::from_str(&payload_str).unwrap_or_else(|_| json!({}));
        if let Some(obj) = payload.as_object_mut() {
            obj.insert(
                "replacement_path".to_string(),
                json!(resolved.to_string_lossy()),
            );
            obj.insert("replacement_distance".to_string(), json!(check.distance));
        }
        let updated_json = serde_json::to_string(&payload).unwrap_or_else(|_| "{}".to_string());
        let _ = self.conn.execute(
            "UPDATE staging_items SET payload_json = ?1, source_state = 'replacement_attached' WHERE staging_id = ?2",
            params![updated_json, staging_id],
        );
        let _ = add_event_log(
            self.conn,
            "staging_replacement_attached",
            "system",
            "staging_item",
            staging_id,
            &json!({"reason": "staging_media_service"}),
            None,
            Some(&json!({"path": resolved.to_string_lossy(), "distance": check.distance})),
            None,
        );
        SourceResolution {
            state: "replacement_attached".to_string(),
            path: Some(resolved),
        }
    }

    fn face_id(&self, staging_id: i64) -> Option<i64> {
        let row: Option<(String, String, Option<i64>, Option<i64>)> = self
            .conn
            .query_row(
                "SELECT item_type, payload_json, representative_face_id, subcluster_id
                 FROM staging_items WHERE staging_id = ?1",
                params![staging_id],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
            )
            .optional()
            .ok()
            .flatten();
        let (item_type, payload_json, rep_face_id, sub_id) = row?;
        if let Some(fid) = rep_face_id {
            return Some(fid);
        }
        let payload: Value = serde_json::from_str(&payload_json).unwrap_or_else(|_| json!({}));
        if let Some(fid) = payload.get("face_id").and_then(|v| v.as_i64()) {
            return Some(fid);
        }
        if let Some(fid) = payload
            .get("face_ids")
            .and_then(|v| v.as_array())
            .and_then(|arr| arr.first())
            .and_then(|v| v.as_i64())
        {
            return Some(fid);
        }
        if item_type == "suggested_split" {
            if let Some(fid) = payload
                .get("proposed_clusters")
                .and_then(|v| v.as_array())
                .and_then(|g| g.first())
                .and_then(|v| v.as_array())
                .and_then(|arr| arr.first())
                .and_then(|v| v.as_i64())
            {
                return Some(fid);
            }
        }
        let target_sub = sub_id.or_else(|| payload.get("subcluster_id").and_then(|v| v.as_i64()));
        if let Some(sid) = target_sub {
            if let Ok(Some(fid)) = self
                .conn
                .query_row(
                    "SELECT face_id FROM subcluster_members WHERE subcluster_id = ?1 LIMIT 1",
                    params![sid],
                    |r| r.get::<_, i64>(0),
                )
                .optional()
            {
                return Some(fid);
            }
        }
        None
    }

    fn frame_timestamp(&self, staging_id: i64) -> Option<f64> {
        let payload_str: String = self
            .conn
            .query_row(
                "SELECT payload_json FROM staging_items WHERE staging_id = ?1",
                params![staging_id],
                |r| r.get(0),
            )
            .optional()
            .ok()
            .flatten()?;
        let payload: Value = serde_json::from_str(&payload_str).ok()?;
        payload.get("frame_timestamp").and_then(|v| v.as_f64())
    }

    fn find_best_video_face_frame(
        &self,
        staging_id: i64,
        video_path: &Path,
        engine_cache: &InferenceEngineCache,
        out_bbox: &mut Option<[f32; 4]>,
    ) -> Option<image::RgbImage> {
        let cfg = ConfigStore::new(self.conn);
        let engines = engine_cache.get(&cfg.gpu_backend(), cfg.gpu_device_id()).ok()?;
        let target_vec = self.representative_embedding(staging_id);

        let duration = probe_video_duration(video_path).unwrap_or(0.0);
        let sample_times: Vec<f64> = if duration > 0.5 {
            [0.05, 0.15, 0.28, 0.42, 0.56, 0.70, 0.84, 0.95]
                .iter()
                .map(|r| duration * r)
                .collect()
        } else {
            vec![0.0]
        };

        let mut best_match: Option<(f32, f64, [f32; 4], image::RgbImage)> = None;
        for ts in sample_times {
            let Some(frame) = extract_video_frame_at(video_path, ts) else {
                continue;
            };
            let faces = {
                let mut pair = lock_unpoisoned(&engines);
                pair.face.detect_faces(&frame).ok()
            };
            let Some(faces) = faces else {
                continue;
            };
            for f in faces {
                let Some(ref emb) = f.embedding else {
                    continue;
                };
                let score = if let Some(ref tv) = target_vec {
                    1.0 - cosine_distance(emb, tv)
                } else {
                    calculate_quality_score(&frame, f.bbox, f.pose.map(|(p, y)| (y, p)))
                        + f.det_score * 0.2
                };
                let bbox_xywh = [
                    f.bbox[0],
                    f.bbox[1],
                    (f.bbox[2] - f.bbox[0]).max(0.0),
                    (f.bbox[3] - f.bbox[1]).max(0.0),
                ];
                if best_match
                    .as_ref()
                    .map(|b| score > b.0)
                    .unwrap_or(true)
                {
                    best_match = Some((score, ts, bbox_xywh, frame.clone()));
                }
            }
        }

        let (_, best_ts, best_bbox, best_frame) = best_match?;
        *out_bbox = Some(best_bbox);

        // Persist discovered frame_timestamp and bbox so future preview reads are instant.
        if let Ok(payload_str) = self.conn.query_row(
            "SELECT payload_json FROM staging_items WHERE staging_id = ?1",
            params![staging_id],
            |r| r.get::<_, String>(0),
        ) {
            let mut pval: Value =
                serde_json::from_str(&payload_str).unwrap_or_else(|_| json!({}));
            if let Some(obj) = pval.as_object_mut() {
                obj.insert("frame_timestamp".to_string(), json!(best_ts));
            }
            if let Ok(updated) = serde_json::to_string(&pval) {
                let _ = self.conn.execute(
                    "UPDATE staging_items SET payload_json = ?1 WHERE staging_id = ?2",
                    params![updated, staging_id],
                );
            }
        }
        if let Some(fid) = self.face_id(staging_id) {
            let _ = self.conn.execute(
                "UPDATE faces SET bbox_x = ?1, bbox_y = ?2, bbox_w = ?3, bbox_h = ?4 WHERE face_id = ?5",
                params![
                    best_bbox[0] as f64,
                    best_bbox[1] as f64,
                    best_bbox[2] as f64,
                    best_bbox[3] as f64,
                    fid
                ],
            );
        }

        Some(best_frame)
    }

    fn face_bbox(&self, staging_id: i64) -> Option<[f32; 4]> {
        let fid = self.face_id(staging_id)?;
        let (x, y, w, h): (Option<f64>, Option<f64>, Option<f64>, Option<f64>) = self
            .conn
            .query_row(
                "SELECT bbox_x, bbox_y, bbox_w, bbox_h FROM faces WHERE face_id = ?1",
                params![fid],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
            )
            .optional()
            .ok()
            .flatten()?;
        Some([x? as f32, y? as f32, w? as f32, h? as f32])
    }

    fn representative_embedding(&self, staging_id: i64) -> Option<Vec<f32>> {
        let fid = self.face_id(staging_id)?;
        let blob: Vec<u8> = self
            .conn
            .query_row(
                "SELECT e.vector FROM faces f JOIN embeddings e ON e.embedding_id = f.embedding_id WHERE f.face_id = ?1",
                params![fid],
                |r| r.get(0),
            )
            .optional()
            .ok()
            .flatten()?;
        Some(bytes_to_vec(&blob))
    }

    fn photo_info(&self, staging_id: i64) -> Option<(i64, String, String)> {
        let row: Option<(Option<i64>, String)> = self
            .conn
            .query_row(
                "SELECT photo_id, payload_json FROM staging_items WHERE staging_id = ?1",
                params![staging_id],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()
            .ok()
            .flatten();
        let (item_photo_id, payload_json) = row?;
        let mut pid = item_photo_id;
        if pid.is_none() {
            if let Some(fid) = self.face_id(staging_id) {
                pid = self
                    .conn
                    .query_row("SELECT photo_id FROM faces WHERE face_id = ?1", params![fid], |r| {
                        r.get(0)
                    })
                    .optional()
                    .ok()
                    .flatten();
            }
        }
        if pid.is_none() {
            let payload: Value = serde_json::from_str(&payload_json).unwrap_or_else(|_| json!({}));
            pid = payload.get("photo_id").and_then(|v| v.as_i64());
        }
        let pid = pid?;
        let (path, hash): (String, String) = self
            .conn
            .query_row(
                "SELECT file_path, file_hash FROM photos WHERE photo_id = ?1",
                params![pid],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()
            .ok()
            .flatten()?;
        Some((pid, path, hash))
    }
}

/// Find a file matching `file_hash` inside `output_dir`, never following symlinks outside
/// `output_dir`, never touching `DoNot_Scan`, and never returning preview cache files.
pub fn find_managed_hash(output_dir: &Path, preview_dir: &Path, file_hash: &str) -> Option<PathBuf> {
    let out_root = normalized_path(output_dir);
    let prev_root = normalized_path(preview_dir);
    if !out_root.is_dir() {
        return None;
    }
    let mut walker = WalkDir::new(&out_root).follow_links(false).into_iter();
    while let Some(Ok(entry)) = walker.next() {
        let path = entry.path();
        if entry.file_type().is_dir() {
            if is_forbidden_path(path, &out_root) {
                walker.skip_current_dir();
            }
            continue;
        }
        if let Ok(resolved) = fs::canonicalize(path) {
            if is_forbidden_path(&resolved, &out_root)
                || !resolved.starts_with(&out_root)
                || resolved.starts_with(&prev_root)
            {
                continue;
            }
            if sha256_file(&resolved).ok().as_deref() == Some(file_hash) {
                return Some(resolved);
            }
        }
    }
    None
}

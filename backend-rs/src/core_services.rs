use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::Path;
use std::sync::{Arc, Mutex};

use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};

use crate::config::{home_dir, is_scan_video_path, ConfigStore};
use crate::db::{add_event_log, utc_now_str};
use crate::engine::{decode_rgb_image, lock_unpoisoned, EnginePair, MODEL_VERSION_TAG};
use crate::error::{ApiError, ApiResult};
use crate::library_paths::{move_file_cross_fs, sha256_file};
use crate::math::{
    bytes_to_vec, calculate_quality_score, compute_accept_threshold, cosine_distance,
    effective_accept_threshold, l2_normalize, link_faces_to_bodies, mean_normalized_vector,
    pairwise_stats, run_dbscan_refinement, suppress_overlapping_faces, update_exemplar_pairs,
    vec_to_bytes, DEFAULT_THRESHOLD,
};
use crate::organizer::StagingAllocationService;

pub const DETECT_CONF_MIN: f32 = 0.5;
pub const QUALITY_MIN: f32 = 0.3;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum IngestDisposition {
    Ingested,
    Skipped,
    Corrupt,
}

#[derive(Clone, Debug)]
pub struct IngestResult {
    pub photo_id: Option<i64>,
    pub photo_status: Option<String>,
    pub disposition: IngestDisposition,
}

#[derive(Clone, Debug)]
pub struct ActiveSubcluster {
    pub subcluster_id: i64,
    pub person_id: Option<i64>,
    pub custom_threshold: Option<f32>,
    pub exemplar_face_ids: Vec<i64>,
    pub exemplars: Vec<Vec<f32>>,
    pub member_count: usize,
    pub intra_mean: f32,
    pub intra_std: f32,
}

pub fn load_active_subclusters_with_exemplars(
    conn: &Connection,
    model_version_id: Option<i64>,
) -> ApiResult<Vec<ActiveSubcluster>> {
    // Allow legacy `"latest"` model_version rows (created before unification to `bgr-v1`)
    // to match alongside the requested `bgr-v1` version so existing DBs never lose exemplars.
    let mut compat_mvs: HashSet<i64> = HashSet::new();
    if let Some(req_mv) = model_version_id {
        compat_mvs.insert(req_mv);
        let mut mv_stmt = conn.prepare(
            "SELECT model_version_id FROM model_versions WHERE model_name = 'buffalo_l' AND version_tag IN ('bgr-v1', 'latest')",
        )?;
        for mid in mv_stmt.query_map([], |r| r.get::<_, i64>(0))?.flatten() {
            compat_mvs.insert(mid);
        }
    }

    let mut rows_out = Vec::new();
    let mut stmt = conn.prepare(
        "SELECT s.subcluster_id, s.person_id, p.custom_threshold,
                COALESCE(s.exemplar_face_ids, '[]'),
                COALESCE(s.member_count, 0), COALESCE(s.intra_mean, 0.0),
                COALESCE(s.intra_std, 0.0), s.centroid_vector
         FROM subclusters s
         LEFT JOIN persons p ON p.person_id = s.person_id
         WHERE s.status = 'active'",
    )?;
    let subs: Vec<(i64, Option<i64>, Option<f64>, String, i64, f64, f64, Option<Vec<u8>>)> = stmt
        .query_map([], |r| {
            Ok((
                r.get(0)?,
                r.get(1)?,
                r.get(2)?,
                r.get(3)?,
                r.get(4)?,
                r.get(5)?,
                r.get(6)?,
                r.get(7)?,
            ))
        })?
        .filter_map(Result::ok)
        .collect();

    for (sub_id, person_id, custom_th, ex_json, mcount, imean, istd, centroid) in subs {
        let ex_ids: Vec<i64> = serde_json::from_str(&ex_json).unwrap_or_default();
        let mut kept_ids = Vec::new();
        let mut ex_vecs = Vec::new();
        for fid in ex_ids {
            let row: Option<(Vec<u8>, Option<i64>, Option<i64>)> = conn
                .query_row(
                    "SELECT e.vector, f.model_version_id, e.model_version_id
                     FROM faces f JOIN embeddings e ON e.embedding_id = f.embedding_id
                     WHERE f.face_id = ?1",
                    params![fid],
                    |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
                )
                .optional()?;
            if let Some((blob, f_mv, e_mv)) = row {
                if !compat_mvs.is_empty() {
                    if let Some(mv) = f_mv {
                        if !compat_mvs.contains(&mv) {
                            continue;
                        }
                    }
                    if let Some(mv) = e_mv {
                        if !compat_mvs.contains(&mv) {
                            continue;
                        }
                    }
                }
                let vec = bytes_to_vec(&blob);
                if !vec.is_empty() {
                    kept_ids.push(fid);
                    ex_vecs.push(vec);
                }
            }
        }
        if ex_vecs.is_empty() {
            if let Some(cblob) = centroid {
                let cvec = bytes_to_vec(&cblob);
                if !cvec.is_empty() {
                    ex_vecs.push(cvec);
                }
            }
        }
        if !ex_vecs.is_empty() {
            rows_out.push(ActiveSubcluster {
                subcluster_id: sub_id,
                person_id,
                custom_threshold: custom_th.map(|v| v as f32),
                exemplar_face_ids: kept_ids,
                exemplars: ex_vecs,
                member_count: mcount.max(0) as usize,
                intra_mean: imean as f32,
                intra_std: istd as f32,
            });
        }
    }
    Ok(rows_out)
}

pub fn get_or_create_model_version(conn: &Connection, dim: i64, version_tag: &str) -> ApiResult<i64> {
    if let Some(id) = conn
        .query_row(
            "SELECT model_version_id FROM model_versions WHERE model_name = 'buffalo_l' AND version_tag = ?1 LIMIT 1",
            params![version_tag],
            |r| r.get::<_, i64>(0),
        )
        .optional()?
    {
        return Ok(id);
    }
    let now = utc_now_str();
    if version_tag == MODEL_VERSION_TAG {
        conn.execute(
            "UPDATE model_versions SET deprecated_at = ?1 WHERE model_name = 'buffalo_l' AND deprecated_at IS NULL",
            params![now],
        )?;
    }
    conn.execute(
        "INSERT INTO model_versions (model_name, version_tag, dim, activated_at) VALUES ('buffalo_l', ?1, ?2, ?3)",
        params![version_tag, dim, now],
    )?;
    Ok(conn.last_insert_rowid())
}

#[allow(dead_code)]
pub struct AssignmentResult {
    pub person_id: Option<i64>,
    pub subcluster_id: i64,
    pub staged: bool,
}

pub fn assign_face_to_subclusters(
    conn: &Connection,
    face_id: i64,
    photo_id: i64,
    embedding: &[f32],
    subclusters: &mut [ActiveSubcluster],
    review_margin: f32,
    k: f32,
) -> ApiResult<AssignmentResult> {
    let mut best_idx: Option<usize> = None;
    let mut best_distance = 1.0f32;

    for (idx, sub) in subclusters.iter().enumerate() {
        for ex in &sub.exemplars {
            let d = cosine_distance(embedding, ex);
            if d < best_distance {
                best_distance = d;
                best_idx = Some(idx);
            }
        }
    }

    let cfg = ConfigStore::new(conn);
    let threshold_preset = cfg
        .get("threshold_preset")
        .unwrap_or_else(|| "normal".to_string());
    let max_exemplars = cfg.max_exemplars();

    let now = utc_now_str();
    if let Some(idx) = best_idx {
        let sub = &mut subclusters[idx];
        let accept_thresh = effective_accept_threshold(
            sub.member_count,
            if sub.intra_mean > 0.0 {
                sub.intra_mean
            } else {
                DEFAULT_THRESHOLD
            },
            sub.intra_std,
            k,
            sub.custom_threshold,
            &threshold_preset,
        );
        let review_thresh = accept_thresh + review_margin;

        if best_distance <= accept_thresh {
            conn.execute(
                "INSERT OR IGNORE INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
                 VALUES (?1, ?2, ?3, 'auto', ?4)",
                params![sub.subcluster_id, face_id, best_distance as f64, now],
            )?;
            let pairs: Vec<(i64, Vec<f32>)> = if sub.exemplar_face_ids.len() == sub.exemplars.len()
            {
                sub.exemplar_face_ids
                    .iter()
                    .copied()
                    .zip(sub.exemplars.iter().cloned())
                    .collect()
            } else {
                sub.exemplars
                    .iter()
                    .enumerate()
                    .map(|(i, v)| (-(i as i64 + 1), v.clone()))
                    .collect()
            };
            let updated_pairs =
                update_exemplar_pairs(&pairs, face_id, embedding.to_vec(), max_exemplars, true);
            let updated_ids: Vec<i64> = updated_pairs
                .iter()
                .filter_map(|(id, _)| if *id > 0 { Some(*id) } else { None })
                .collect();
            let updated_vecs: Vec<Vec<f32>> = updated_pairs.into_iter().map(|(_, v)| v).collect();
            let (mean, std) = pairwise_stats(&updated_vecs);
            let new_centroid = mean_normalized_vector(&updated_vecs).map(|v| vec_to_bytes(&v));
            sub.member_count += 1;
            sub.intra_mean = mean;
            sub.intra_std = std;
            sub.exemplar_face_ids = updated_ids.clone();
            sub.exemplars = updated_vecs;

            let ids_json = serde_json::to_string(&updated_ids)?;
            conn.execute(
                "UPDATE subclusters SET exemplar_face_ids = ?1, centroid_vector = COALESCE(?2, centroid_vector), member_count = ?3, intra_mean = ?4, intra_std = ?5, updated_at = ?6 WHERE subcluster_id = ?7",
                params![ids_json, new_centroid, sub.member_count as i64, mean as f64, std as f64, now, sub.subcluster_id],
            )?;
            add_event_log(
                conn,
                "auto_assign_face",
                "system",
                "face",
                face_id,
                &json!({
                    "algorithm": "online_assignment",
                    "distance_to_nearest_exemplar": best_distance,
                    "accept_threshold_used": accept_thresh,
                }),
                None,
                None,
                None,
            )?;
            return Ok(AssignmentResult {
                person_id: sub.person_id,
                subcluster_id: sub.subcluster_id,
                staged: sub.person_id.is_none(),
            });
        } else if best_distance <= review_thresh {
            let payload = json!({
                "face_id": face_id,
                "candidate_subcluster_id": sub.subcluster_id,
                "distance": best_distance,
            });
            conn.execute(
                "INSERT INTO staging_items (item_type, payload_json, created_at, photo_id, representative_face_id, subcluster_id, review_state)
                 VALUES ('uncertain_face', ?1, ?2, ?3, ?4, ?5, 'open')",
                params![serde_json::to_string(&payload)?, now, photo_id, face_id, sub.subcluster_id],
            )?;
            add_event_log(
                conn,
                "face_low_quality_staged",
                "system",
                "face",
                face_id,
                &json!({
                    "reason": "uncertain_face_review_margin",
                    "distance": best_distance,
                    "threshold": accept_thresh,
                }),
                None,
                None,
                None,
            )?;
            return Ok(AssignmentResult {
                person_id: None,
                subcluster_id: sub.subcluster_id,
                staged: true,
            });
        }
    }

    // Check existing unidentified groups
    let mut matching_group: Option<(i64, String, i64, f32)> = None;
    {
        let mut stmt = conn.prepare(
            "SELECT subcluster_id, COALESCE(exemplar_face_ids, '[]'), COALESCE(member_count, 0),
                    COALESCE(intra_mean, 0.0), COALESCE(intra_std, 0.0), centroid_vector
             FROM subclusters WHERE person_id IS NULL AND status = 'unidentified'",
        )?;
        for row in stmt.query_map([], |r| {
            Ok((
                r.get::<_, i64>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, i64>(2)?,
                r.get::<_, f64>(3)?,
                r.get::<_, f64>(4)?,
                r.get::<_, Option<Vec<u8>>>(5)?,
            ))
        })? {
            let (gid, ex_json, mcount, imean, istd, cblob) = row?;
            let Some(blob) = cblob else { continue };
            let gvec = bytes_to_vec(&blob);
            if gvec.len() != embedding.len() {
                continue;
            }
            let dist = cosine_distance(embedding, &gvec);
            let thresh = effective_accept_threshold(
                mcount.max(0) as usize,
                if imean > 0.0 { imean as f32 } else { DEFAULT_THRESHOLD },
                istd as f32,
                k,
                None,
                &threshold_preset,
            )
            .max(0.42);
            if dist <= thresh {
                if matching_group.as_ref().map(|m| dist < m.3).unwrap_or(true) {
                    matching_group = Some((gid, ex_json, mcount, dist));
                }
            }
        }
    }

    if let Some((gid, ex_json, mcount, dist)) = matching_group {
        let ex_ids: Vec<i64> = serde_json::from_str(&ex_json).unwrap_or_default();
        let mut pairs: Vec<(i64, Vec<f32>)> = Vec::new();
        for fid in ex_ids {
            if let Ok(Some(blob)) = conn
                .query_row(
                    "SELECT e.vector FROM faces f JOIN embeddings e ON e.embedding_id = f.embedding_id WHERE f.face_id = ?1",
                    params![fid],
                    |r| r.get::<_, Vec<u8>>(0),
                )
                .optional()
            {
                let v = bytes_to_vec(&blob);
                if !v.is_empty() {
                    pairs.push((fid, v));
                }
            }
        }
        let updated_pairs =
            update_exemplar_pairs(&pairs, face_id, embedding.to_vec(), max_exemplars, true);
        let updated_ids: Vec<i64> = updated_pairs.iter().map(|(id, _)| *id).collect();
        let updated_vecs: Vec<Vec<f32>> = updated_pairs.into_iter().map(|(_, v)| v).collect();
        let (mean, std) = pairwise_stats(&updated_vecs);
        let new_centroid = mean_normalized_vector(&updated_vecs).map(|v| vec_to_bytes(&v));

        conn.execute(
            "UPDATE subclusters
             SET exemplar_face_ids = ?1,
                 centroid_vector = COALESCE(?2, centroid_vector),
                 member_count = ?3,
                 intra_mean = ?4,
                 intra_std = ?5,
                 updated_at = ?6
             WHERE subcluster_id = ?7",
            params![
                serde_json::to_string(&updated_ids)?,
                new_centroid,
                mcount + 1,
                mean as f64,
                std as f64,
                now,
                gid
            ],
        )?;
        conn.execute(
            "INSERT OR IGNORE INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
             VALUES (?1, ?2, ?3, 'unidentified_group', ?4)",
            params![gid, face_id, dist as f64, now],
        )?;
        add_event_log(
            conn,
            "unidentified_group_extended",
            "system",
            "subcluster",
            gid,
            &json!({
                "algorithm": "online_assignment",
                "reason": "matches_unidentified_group",
                "distance_to_nearest_exemplar": dist,
            }),
            None,
            None,
            None,
        )?;
        return Ok(AssignmentResult {
            person_id: None,
            subcluster_id: gid,
            staged: true,
        });
    }

    // Create new unidentified group + StagingItem
    conn.execute(
        "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, intra_mean, intra_std, status, created_at, updated_at)
         VALUES (NULL, ?1, ?2, 1, 0.0, 0.0, 'unidentified', ?3, ?3)",
        params![serde_json::to_string(&vec![face_id])?, vec_to_bytes(embedding), now],
    )?;
    let new_sub_id = conn.last_insert_rowid();
    conn.execute(
        "INSERT INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
         VALUES (?1, ?2, 0.0, 'auto', ?3)",
        params![new_sub_id, face_id, now],
    )?;
    conn.execute(
        "INSERT INTO staging_items (item_type, payload_json, created_at, photo_id, representative_face_id, subcluster_id, review_state)
         VALUES ('unidentified_group', ?1, ?2, ?3, ?4, ?5, 'open')",
        params![
            serde_json::to_string(&json!({"subcluster_id": new_sub_id, "face_id": face_id}))?,
            now,
            photo_id,
            face_id,
            new_sub_id
        ],
    )?;
    add_event_log(
        conn,
        "unidentified_group_created",
        "system",
        "subcluster",
        new_sub_id,
        &json!({
            "algorithm": "online_assignment",
            "reason": "no_matching_subcluster",
            "distance_to_nearest_exemplar": if best_idx.is_some() { best_distance } else { 1.0 },
            "accept_threshold_used": Value::Null,
        }),
        None,
        Some(&json!({
            "subcluster_id": new_sub_id,
            "exemplar_face_ids": [face_id],
            "member_count": 1,
        })),
        None,
    )?;

    Ok(AssignmentResult {
        person_id: None,
        subcluster_id: new_sub_id,
        staged: true,
    })
}

pub fn assign_face_to_person_subclusters(
    conn: &Connection,
    person_id: i64,
    face_id: i64,
    embedding: &[f32],
    max_exemplars: usize,
    split_threshold: f32,
) -> ApiResult<i64> {
    let now = utc_now_str();
    let subs: Vec<(i64, String, Option<Vec<u8>>, i64)> = {
        let mut stmt = conn.prepare(
            "SELECT subcluster_id, COALESCE(exemplar_face_ids, '[]'), centroid_vector, COALESCE(member_count, 0)
             FROM subclusters WHERE person_id = ?1 AND status = 'active'",
        )?;
        stmt.query_map(params![person_id], |r| {
            Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?))
        })?
        .filter_map(Result::ok)
        .collect()
    };

    if subs.is_empty() {
        conn.execute(
            "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, intra_mean, intra_std, status, created_at, updated_at)
             VALUES (?1, ?2, ?3, 1, 0.0, 0.0, 'active', ?4, ?4)",
            params![person_id, serde_json::to_string(&vec![face_id])?, vec_to_bytes(embedding), now],
        )?;
        let new_id = conn.last_insert_rowid();
        conn.execute(
            "UPDATE persons SET primary_subcluster_id = COALESCE(primary_subcluster_id, ?1) WHERE person_id = ?2",
            params![new_id, person_id],
        )?;
        conn.execute(
            "INSERT OR IGNORE INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
             VALUES (?1, ?2, 0.0, 'manual', ?3)",
            params![new_id, face_id, now],
        )?;
        return Ok(new_id);
    }

    let mut best_sub: Option<(i64, Vec<(i64, Vec<f32>)>, Option<Vec<u8>>, i64)> = None;
    let mut best_dist = 1.0f32;

    for (sub_id, ex_json, centroid, mcount) in subs {
        let ex_ids: Vec<i64> = serde_json::from_str(&ex_json).unwrap_or_default();
        let mut pairs = Vec::new();
        for fid in ex_ids {
            if let Ok(Some(blob)) = conn
                .query_row(
                    "SELECT e.vector FROM faces f JOIN embeddings e ON e.embedding_id = f.embedding_id WHERE f.face_id = ?1",
                    params![fid],
                    |r| r.get::<_, Vec<u8>>(0),
                )
                .optional()
            {
                let v = bytes_to_vec(&blob);
                if !v.is_empty() {
                    pairs.push((fid, v));
                }
            }
        }
        let min_d = if !pairs.is_empty() {
            pairs
                .iter()
                .map(|(_, v)| cosine_distance(embedding, v))
                .fold(1.0f32, f32::min)
        } else if let Some(ref cblob) = centroid {
            cosine_distance(embedding, &bytes_to_vec(cblob))
        } else {
            1.0
        };
        if min_d < best_dist {
            best_dist = min_d;
            best_sub = Some((sub_id, pairs, centroid, mcount));
        }
    }

    let Some((best_id, best_pairs, best_centroid, best_mcount)) = best_sub else {
        unreachable!()
    };

    if best_dist > split_threshold {
        conn.execute(
            "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, intra_mean, intra_std, status, created_at, updated_at)
             VALUES (?1, ?2, ?3, 1, 0.0, 0.0, 'active', ?4, ?4)",
            params![person_id, serde_json::to_string(&vec![face_id])?, vec_to_bytes(embedding), now],
        )?;
        let new_id = conn.last_insert_rowid();
        conn.execute(
            "INSERT OR IGNORE INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
             VALUES (?1, ?2, 0.0, 'manual', ?3)",
            params![new_id, face_id, now],
        )?;
        return Ok(new_id);
    }

    let inserted = conn.execute(
        "INSERT OR IGNORE INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
         VALUES (?1, ?2, ?3, 'manual', ?4)",
        params![best_id, face_id, best_dist as f64, now],
    )?;
    let new_count = best_mcount + if inserted > 0 { 1 } else { 0 };
    let updated_pairs =
        update_exemplar_pairs(&best_pairs, face_id, embedding.to_vec(), max_exemplars, true);
    let updated_ids: Vec<i64> = updated_pairs.iter().map(|(id, _)| *id).collect();
    let updated_vecs: Vec<Vec<f32>> = updated_pairs.into_iter().map(|(_, v)| v).collect();
    let (mean, std) = pairwise_stats(&updated_vecs);

    let new_centroid = if let Some(cblob) = best_centroid {
        let old = bytes_to_vec(&cblob);
        if old.len() == embedding.len() {
            let mixed: Vec<f32> = old
                .iter()
                .zip(embedding.iter())
                .map(|(a, b)| a * 0.9 + b * 0.1)
                .collect();
            Some(vec_to_bytes(&l2_normalize(&mixed)))
        } else {
            Some(cblob)
        }
    } else {
        Some(vec_to_bytes(embedding))
    };

    conn.execute(
        "UPDATE subclusters SET exemplar_face_ids = ?1, member_count = ?2, intra_mean = ?3, intra_std = ?4, centroid_vector = ?5, updated_at = ?6 WHERE subcluster_id = ?7",
        params![
            serde_json::to_string(&updated_ids)?,
            new_count,
            mean as f64,
            std as f64,
            new_centroid,
            now,
            best_id
        ],
    )?;
    Ok(best_id)
}

pub struct RescanRemoval {
    pub photo_id: i64,
    pub affected_subcluster_ids: HashSet<i64>,
    pub staging_item_ids: HashSet<i64>,
}

pub fn remove_existing_photo_for_rescan(
    conn: &Connection,
    file_path: &str,
    file_hash: &str,
) -> ApiResult<Option<RescanRemoval>> {
    let photo_id: Option<i64> = conn
        .query_row(
            "SELECT photo_id FROM photos WHERE file_path = ?1",
            params![file_path],
            |r| r.get(0),
        )
        .optional()?
        .or_else(|| {
            conn.query_row(
                "SELECT photo_id FROM photos WHERE file_hash = ?1",
                params![file_hash],
                |r| r.get(0),
            )
            .optional()
            .ok()
            .flatten()
        });
    let Some(photo_id) = photo_id else {
        return Ok(None);
    };

    // Preserve manual identity authority before removing faces
    let manual_person_ids: Vec<i64> = {
        let mut stmt = conn.prepare(
            "SELECT DISTINCT s.person_id
             FROM subclusters s
             JOIN subcluster_members sm ON sm.subcluster_id = s.subcluster_id
             JOIN faces f ON f.face_id = sm.face_id
             WHERE f.photo_id = ?1 AND sm.assignment_method = 'manual' AND s.person_id IS NOT NULL",
        )?;
        stmt.query_map(params![photo_id], |r| r.get(0))?
            .filter_map(Result::ok)
            .collect()
    };
    for pid in manual_person_ids {
        let existing: Option<i64> = conn
            .query_row(
                "SELECT assignment_id FROM photo_identity_assignments WHERE photo_id = ?1 AND person_id = ?2 LIMIT 1",
                params![photo_id, pid],
                |r| r.get(0),
            )
            .optional()?;
        if let Some(aid) = existing {
            conn.execute(
                "UPDATE photo_identity_assignments SET authority = 'manual' WHERE assignment_id = ?1",
                params![aid],
            )?;
        } else {
            conn.execute(
                "INSERT INTO photo_identity_assignments (photo_id, person_id, evidence_type, face_id, assignment_method, authority)
                 VALUES (?1, ?2, 'face', NULL, 'user_confirmed', 'manual')",
                params![photo_id, pid],
            )?;
        }
    }

    conn.execute(
        "DELETE FROM photo_identity_assignments WHERE photo_id = ?1 AND (authority IS NULL OR authority != 'manual')",
        params![photo_id],
    )?;

    let faces: Vec<(i64, Option<i64>)> = {
        let mut stmt = conn.prepare("SELECT face_id, embedding_id FROM faces WHERE photo_id = ?1")?;
        stmt.query_map(params![photo_id], |r| Ok((r.get(0)?, r.get(1)?)))?
            .filter_map(Result::ok)
            .collect()
    };
    let face_ids: HashSet<i64> = faces.iter().map(|(fid, _)| *fid).collect();
    let mut subcluster_ids = HashSet::new();
    for &fid in &face_ids {
        let mut stmt = conn.prepare("SELECT subcluster_id FROM subcluster_members WHERE face_id = ?1")?;
        for sid in stmt.query_map(params![fid], |r| r.get::<_, i64>(0))?.flatten() {
            subcluster_ids.insert(sid);
        }
    }

    let mut staging_item_ids = HashSet::new();
    let open_items: Vec<(i64, Option<i64>, Option<i64>, Option<i64>, String, Option<String>)> = {
        let mut stmt = conn.prepare(
            "SELECT staging_id, photo_id, representative_face_id, subcluster_id, payload_json, tags_json
             FROM staging_items WHERE resolved_at IS NULL",
        )?;
        stmt.query_map([], |r| {
            Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?, r.get(5)?))
        })?
        .filter_map(Result::ok)
        .collect()
    };

    for (sid, s_pid, s_fid, s_sub, payload_json, tags_json) in open_items {
        let typed_match = s_pid == Some(photo_id)
            || s_fid.map(|f| face_ids.contains(&f)).unwrap_or(false)
            || s_sub.map(|s| subcluster_ids.contains(&s)).unwrap_or(false);
        let payload_match = payload_references(&payload_json, &face_ids, &subcluster_ids);
        if typed_match || payload_match {
            staging_item_ids.insert(sid);
            let mut tags: Vec<String> = tags_json
                .as_deref()
                .and_then(|t| serde_json::from_str(t).ok())
                .unwrap_or_default();
            if !tags.iter().any(|t| t == "scan_result_changed") {
                tags.push("scan_result_changed".to_string());
            }
            tags.sort();
            conn.execute(
                "UPDATE staging_items SET tags_json = ?1, photo_id = NULL, representative_face_id = NULL, subcluster_id = NULL WHERE staging_id = ?2",
                params![serde_json::to_string(&tags)?, sid],
            )?;
        }
    }

    for &fid in &face_ids {
        conn.execute(
            "UPDATE photo_identity_assignments SET face_id = NULL WHERE face_id = ?1",
            params![fid],
        )?;
        conn.execute(
            "UPDATE staging_items SET representative_face_id = NULL WHERE representative_face_id = ?1",
            params![fid],
        )?;
        conn.execute(
            "UPDATE bodies SET linked_face_id = NULL WHERE linked_face_id = ?1",
            params![fid],
        )?;
        conn.execute("DELETE FROM subcluster_members WHERE face_id = ?1", params![fid])?;
    }
    conn.execute("DELETE FROM bodies WHERE photo_id = ?1", params![photo_id])?;
    conn.execute("DELETE FROM faces WHERE photo_id = ?1", params![photo_id])?;

    for (_, eid_opt) in faces {
        if let Some(eid) = eid_opt {
            let still_used: bool = conn
                .query_row(
                    "SELECT EXISTS(SELECT 1 FROM faces WHERE embedding_id = ?1)",
                    params![eid],
                    |r| r.get(0),
                )
                .unwrap_or(false);
            if !still_used {
                let _ = conn.execute("DELETE FROM embeddings WHERE embedding_id = ?1", params![eid]);
            }
        }
    }

    Ok(Some(RescanRemoval {
        photo_id,
        affected_subcluster_ids: subcluster_ids,
        staging_item_ids,
    }))
}

fn payload_references(payload: &str, face_ids: &HashSet<i64>, sub_ids: &HashSet<i64>) -> bool {
    let Ok(Value::Object(map)) = serde_json::from_str::<Value>(payload) else {
        return false;
    };
    let check_set = |val: &Value, set: &HashSet<i64>| -> bool {
        if let Some(n) = val.as_i64() {
            return set.contains(&n);
        }
        if let Some(arr) = val.as_array() {
            return arr.iter().any(|v| v.as_i64().map(|n| set.contains(&n)).unwrap_or(false));
        }
        false
    };
    for k in ["face_id", "face_ids", "source_face_id", "target_face_id"] {
        if let Some(v) = map.get(k) {
            if check_set(v, face_ids) {
                return true;
            }
        }
    }
    for k in ["subcluster_id", "candidate_subcluster_id", "subcluster_ids"] {
        if let Some(v) = map.get(k) {
            if check_set(v, sub_ids) {
                return true;
            }
        }
    }
    false
}

pub fn rebuild_subclusters(conn: &Connection, subcluster_ids: &HashSet<i64>) -> ApiResult<Vec<i64>> {
    let mut sorted: Vec<i64> = subcluster_ids.iter().copied().collect();
    sorted.sort_unstable();
    let mut rebuilt = Vec::new();
    let now = utc_now_str();

    for sub_id in sorted {
        let person_id: Option<Option<i64>> = conn
            .query_row(
                "SELECT person_id FROM subclusters WHERE subcluster_id = ?1",
                params![sub_id],
                |r| r.get(0),
            )
            .optional()?;
        let Some(person_id) = person_id else { continue };

        let members: Vec<i64> = {
            let mut stmt = conn.prepare(
                "SELECT face_id FROM subcluster_members WHERE subcluster_id = ?1 ORDER BY face_id",
            )?;
            stmt.query_map(params![sub_id], |r| r.get(0))?
                .filter_map(Result::ok)
                .collect()
        };
        let member_count = members.len();
        let mut rows = Vec::new();
        for fid in &members {
            if let Ok(Some(blob)) = conn
                .query_row(
                    "SELECT e.vector FROM faces f JOIN embeddings e ON e.embedding_id = f.embedding_id WHERE f.face_id = ?1",
                    params![fid],
                    |r| r.get::<_, Vec<u8>>(0),
                )
                .optional()
            {
                let v = bytes_to_vec(&blob);
                if !v.is_empty() {
                    rows.push((*fid, v));
                }
            }
        }

        let status = if member_count == 0 { "inactive" } else { "active" };
        if rows.is_empty() {
            conn.execute(
                "UPDATE subclusters SET member_count = ?1, exemplar_face_ids = '[]', centroid_vector = NULL, intra_mean = 0.0, intra_std = 0.0, status = ?2, updated_at = ?3 WHERE subcluster_id = ?4",
                params![member_count as i64, status, now, sub_id],
            )?;
        } else {
            let ex_rows = &rows[..rows.len().min(8)];
            let ex_ids: Vec<i64> = ex_rows.iter().map(|(id, _)| *id).collect();
            let ex_vecs: Vec<Vec<f32>> = ex_rows.iter().map(|(_, v)| v.clone()).collect();
            let centroid = mean_normalized_vector(&ex_vecs).map(|v| vec_to_bytes(&v));
            let (mean, std) = pairwise_stats(&ex_vecs);
            conn.execute(
                "UPDATE subclusters SET member_count = ?1, exemplar_face_ids = ?2, centroid_vector = ?3, intra_mean = ?4, intra_std = ?5, status = ?6, updated_at = ?7 WHERE subcluster_id = ?8",
                params![
                    member_count as i64,
                    serde_json::to_string(&ex_ids)?,
                    centroid,
                    mean as f64,
                    std as f64,
                    status,
                    now,
                    sub_id
                ],
            )?;
            if let Some(pid) = person_id {
                let dyn_thresh = compute_accept_threshold(member_count, mean, std, 1.5);
                conn.execute(
                    "UPDATE persons SET dynamic_threshold = ?1 WHERE person_id = ?2 AND (primary_subcluster_id = ?3 OR primary_subcluster_id IS NULL)",
                    params![dyn_thresh as f64, pid, sub_id],
                )?;
            }
        }
        rebuilt.push(sub_id);
    }
    Ok(rebuilt)
}

pub fn remap_staging_references(
    conn: &Connection,
    removal: &RescanRemoval,
    replacement_photo_id: Option<i64>,
    replacement_face_id: Option<i64>,
    replacement_subcluster_id: Option<i64>,
) -> ApiResult<()> {
    for &sid in &removal.staging_item_ids {
        let tags_json: Option<String> = conn
            .query_row(
                "SELECT tags_json FROM staging_items WHERE staging_id = ?1 AND resolved_at IS NULL",
                params![sid],
                |r| r.get(0),
            )
            .optional()?
            .flatten();
        let mut tags: HashSet<String> = tags_json
            .as_deref()
            .and_then(|s| serde_json::from_str::<Vec<String>>(s).ok())
            .unwrap_or_default()
            .into_iter()
            .collect();
        if let (Some(rpid), Some(rfid)) = (replacement_photo_id, replacement_face_id) {
            tags.remove("replacement_pending");
            tags.remove("missing_source");
            let mut sorted: Vec<String> = tags.into_iter().collect();
            sorted.sort();
            conn.execute(
                "UPDATE staging_items SET photo_id = ?1, representative_face_id = ?2, subcluster_id = ?3, tags_json = ?4 WHERE staging_id = ?5",
                params![rpid, rfid, replacement_subcluster_id, serde_json::to_string(&sorted)?, sid],
            )?;
        } else {
            tags.insert("replacement_pending".to_string());
            let mut sorted: Vec<String> = tags.into_iter().collect();
            sorted.sort();
            conn.execute(
                "UPDATE staging_items SET tags_json = ?1 WHERE staging_id = ?2",
                params![serde_json::to_string(&sorted)?, sid],
            )?;
        }
    }
    Ok(())
}

/// Full media ingestion pipeline (image + video) matching `IngestionService.ingest_file` 1:1.
/// Acquires the inference engine lock ONLY during ONNX forward passes (never while hashing or committing SQLite).
pub fn ingest_file(
    conn: &mut Connection,
    engines: &Arc<Mutex<EnginePair>>,
    file_path: &Path,
    batch_id: Option<&str>,
    force_reprocess: bool,
) -> ApiResult<IngestResult> {
    let path_str = file_path.to_string_lossy().into_owned();
    if !force_reprocess {
        let exists: Option<i64> = conn
            .query_row(
                "SELECT photo_id FROM photos WHERE file_path = ?1",
                params![path_str],
                |r| r.get(0),
            )
            .optional()?;
        if exists.is_some() {
            return Ok(IngestResult {
                photo_id: None,
                photo_status: None,
                disposition: IngestDisposition::Skipped,
            });
        }
    }

    let file_hash = match sha256_file(file_path) {
        Ok(h) => h,
        Err(_) => {
            return Ok(IngestResult {
                photo_id: None,
                photo_status: None,
                disposition: IngestDisposition::Corrupt,
            });
        }
    };

    if is_scan_video_path(file_path) {
        return ingest_video(conn, engines, file_path, &path_str, &file_hash, batch_id, force_reprocess);
    }

    let now = utc_now_str();
    let tx = conn.transaction()?;

    let removal = if force_reprocess {
        remove_existing_photo_for_rescan(&tx, &path_str, &file_hash)?
    } else {
        None
    };
    let mut rebuilt_ids = if let Some(ref rem) = removal {
        rebuild_subclusters(&tx, &rem.affected_subcluster_ids)?
    } else {
        Vec::new()
    };

    if !force_reprocess {
        if let Some((existing_id, existing_path)) = tx
            .query_row(
                "SELECT photo_id, file_path FROM photos WHERE file_hash = ?1",
                params![file_hash],
                |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)),
            )
            .optional()?
        {
            if !Path::new(&existing_path).is_file() && file_path.is_file() {
                tx.execute(
                    "UPDATE photos SET file_path = ?1 WHERE photo_id = ?2",
                    params![path_str, existing_id],
                )?;
                tx.commit()?;
                return Ok(IngestResult {
                    photo_id: Some(existing_id),
                    photo_status: Some("active".to_string()),
                    disposition: IngestDisposition::Ingested,
                });
            }
            return Ok(IngestResult {
                photo_id: None,
                photo_status: None,
                disposition: IngestDisposition::Skipped,
            });
        }
    }

    let Some(img) = decode_rgb_image(file_path) else {
        if removal.is_some() {
            tx.rollback()?;
            return Ok(IngestResult {
                photo_id: None,
                photo_status: None,
                disposition: IngestDisposition::Corrupt,
            });
        }
        tx.execute(
            "INSERT INTO photos (file_path, file_hash, imported_at, import_batch_id, status) VALUES (?1, ?2, ?3, ?4, 'corrupt')",
            params![path_str, file_hash, now, batch_id],
        )?;
        let pid = tx.last_insert_rowid();
        tx.commit()?;
        return Ok(IngestResult {
            photo_id: Some(pid),
            photo_status: Some("corrupt".to_string()),
            disposition: IngestDisposition::Corrupt,
        });
    };

    let (w, h) = (img.width() as i64, img.height() as i64);
    let photo_id = if let Some(ref rem) = removal {
        tx.execute(
            "UPDATE photos SET file_path = ?1, file_hash = ?2, import_batch_id = ?3, status = 'active', width = ?4, height = ?5 WHERE photo_id = ?6",
            params![path_str, file_hash, batch_id, w, h, rem.photo_id],
        )?;
        rem.photo_id
    } else {
        tx.execute(
            "INSERT INTO photos (file_path, file_hash, imported_at, width, height, import_batch_id, status)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, 'active')",
            params![path_str, file_hash, now, w, h, batch_id],
        )?;
        tx.last_insert_rowid()
    };

    let raw_faces = {
        let mut pair = lock_unpoisoned(engines);
        pair.face.detect_faces(&img)?
    };
    let (detected_faces, overlapping_faces) = suppress_overlapping_faces(raw_faces, 0.90, 0.98);
    for disc in &overlapping_faces {
        add_event_log(
            &tx,
            "face_discarded_overlap",
            "system",
            "photo",
            photo_id,
            &json!({"reason": "face_bbox_iou_above_limit", "iou_limit": 0.6, "detection_confidence": disc.det_score}),
            None,
            None,
            batch_id,
        )?;
    }

    let model_ver_id = if !detected_faces.is_empty() {
        Some(get_or_create_model_version(&tx, 512, MODEL_VERSION_TAG)?)
    } else {
        None
    };

    let mut accepted_faces = Vec::new();
    for f in &detected_faces {
        if f.det_score < DETECT_CONF_MIN {
            add_event_log(
                &tx,
                "face_discarded_detection",
                "system",
                "photo",
                photo_id,
                &json!({"reason": "detection_confidence_below_minimum", "detection_confidence": f.det_score, "detect_conf_min": DETECT_CONF_MIN}),
                None,
                None,
                batch_id,
            )?;
            continue;
        }
        let pose_for_quality = f.pose.map(|(p, y)| (y, p));
        let q = calculate_quality_score(&img, f.bbox, pose_for_quality);
        let emb_id = if q >= QUALITY_MIN {
            if let Some(ref vec) = f.embedding {
                tx.execute(
                    "INSERT INTO embeddings (vector, dim, model_version_id) VALUES (?1, ?2, ?3)",
                    params![vec_to_bytes(vec), vec.len() as i64, model_ver_id],
                )?;
                Some(tx.last_insert_rowid())
            } else {
                None
            }
        } else {
            None
        };

        tx.execute(
            "INSERT INTO faces (photo_id, bbox_x, bbox_y, bbox_w, bbox_h, detection_confidence, quality_score, pose_yaw, pose_pitch, embedding_id, model_version_id, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)",
            params![
                photo_id,
                f.bbox[0] as f64,
                f.bbox[1] as f64,
                (f.bbox[2] - f.bbox[0]) as f64,
                (f.bbox[3] - f.bbox[1]) as f64,
                f.det_score as f64,
                q as f64,
                f.pose.map(|(_, y)| y as f64),
                f.pose.map(|(p, _)| p as f64),
                emb_id,
                if emb_id.is_some() { model_ver_id } else { None },
                now,
            ],
        )?;
        let fid = tx.last_insert_rowid();
        if q < QUALITY_MIN {
            let payload = json!({
                "face_id": fid,
                "photo_id": photo_id,
                "bbox": f.bbox,
                "detection_confidence": f.det_score,
                "quality_score": q,
                "pose_yaw": f.pose.map(|(_, y)| y),
                "pose_pitch": f.pose.map(|(p, _)| p),
            });
            tx.execute(
                "INSERT INTO staging_items (item_type, payload_json, created_at, photo_id, representative_face_id, review_state)
                 VALUES ('uncertain_face', ?1, ?2, ?3, ?4, 'open')",
                params![serde_json::to_string(&payload)?, now, photo_id, fid],
            )?;
        }
        accepted_faces.push((fid, emb_id, f.clone()));
    }

    // Body detection + IoU linking (lock engine only during YOLO forward pass)
    let detected_bodies = {
        let mut pair = lock_unpoisoned(engines);
        pair.yolo.detect_bodies(&img)
    };
    let mut body_boxes = Vec::new();
    for b in &detected_bodies {
        tx.execute(
            "INSERT INTO bodies (photo_id, bbox_x, bbox_y, bbox_w, bbox_h, detection_confidence)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            params![
                photo_id,
                b[0] as f64,
                b[1] as f64,
                (b[2] - b[0]) as f64,
                (b[3] - b[1]) as f64,
                b[4] as f64,
            ],
        )?;
        let bid = tx.last_insert_rowid();
        body_boxes.push((bid, [b[0], b[1], b[2], b[3]]));
    }

    if !accepted_faces.is_empty() && !body_boxes.is_empty() {
        let face_boxes: Vec<(i64, [f32; 4])> = accepted_faces
            .iter()
            .map(|(fid, _, f)| (*fid, f.bbox))
            .collect();
        let links = link_faces_to_bodies(&face_boxes, &body_boxes, 0.3);
        for (fid, bid) in links {
            tx.execute(
                "UPDATE bodies SET linked_face_id = ?1 WHERE body_id = ?2",
                params![fid, bid],
            )?;
        }
    }

    let mut active_subs = load_active_subclusters_with_exemplars(&tx, model_ver_id)?;
    let mut assignments = Vec::new();
    for (fid, emb_id, f) in &accepted_faces {
        if emb_id.is_some() {
            if let Some(ref vec) = f.embedding {
                let res = assign_face_to_subclusters(&tx, *fid, photo_id, vec, &mut active_subs, 0.08, 1.5)?;
                assignments.push((*fid, res));
            }
        }
    }

    if let Some(ref rem) = removal {
        let (rfid, rsub) = if assignments.len() == 1 {
            (Some(assignments[0].0), Some(assignments[0].1.subcluster_id))
        } else {
            (None, None)
        };
        remap_staging_references(&tx, rem, Some(photo_id), rfid, rsub)?;
        rebuilt_ids.extend(rebuild_subclusters(&tx, &rem.affected_subcluster_ids)?);
    }
    rebuilt_ids.sort_unstable();
    rebuilt_ids.dedup();

    add_event_log(
        &tx,
        if force_reprocess {
            "photo_force_rescanned"
        } else {
            "photo_ingested"
        },
        "system",
        "photo",
        photo_id,
        &json!({"reason": "manual_import", "file_path": path_str}),
        None,
        Some(&json!({
            "file_hash": file_hash,
            "faces_detected": detected_faces.len(),
            "bodies_detected": detected_bodies.len(),
            "old_photo_id": removal.as_ref().map(|r| r.photo_id),
            "replacement_photo_id": if force_reprocess { Some(photo_id) } else { None },
            "rebuilt_subcluster_ids": rebuilt_ids,
        })),
        batch_id,
    )?;

    tx.commit()?;
    Ok(IngestResult {
        photo_id: Some(photo_id),
        photo_status: Some("active".to_string()),
        disposition: IngestDisposition::Ingested,
    })
}

fn ingest_video(
    conn: &mut Connection,
    engines: &Arc<Mutex<EnginePair>>,
    file_path: &Path,
    path_str: &str,
    file_hash: &str,
    batch_id: Option<&str>,
    force_reprocess: bool,
) -> ApiResult<IngestResult> {
    let now = utc_now_str();
    let tx = conn.transaction()?;

    let removal = if force_reprocess {
        remove_existing_photo_for_rescan(&tx, path_str, file_hash)?
    } else {
        None
    };

    if !force_reprocess {
        if let Some((existing_id, existing_path)) = tx
            .query_row(
                "SELECT photo_id, file_path FROM photos WHERE file_hash = ?1",
                params![file_hash],
                |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)),
            )
            .optional()?
        {
            if !Path::new(&existing_path).is_file() && file_path.is_file() {
                tx.execute(
                    "UPDATE photos SET file_path = ?1 WHERE photo_id = ?2",
                    params![path_str, existing_id],
                )?;
                tx.commit()?;
                return Ok(IngestResult {
                    photo_id: Some(existing_id),
                    photo_status: Some("active".to_string()),
                    disposition: IngestDisposition::Ingested,
                });
            }
            return Ok(IngestResult {
                photo_id: None,
                photo_status: None,
                disposition: IngestDisposition::Skipped,
            });
        }
    }

    let results = {
        let mut pair = lock_unpoisoned(engines);
        pair.face.analyze_video_faces(file_path)
    };
    let has_error = results.len() == 1 && results[0].error.is_some();
    if force_reprocess && (results.is_empty() || has_error) {
        tx.rollback()?;
        return Ok(IngestResult {
            photo_id: None,
            photo_status: None,
            disposition: IngestDisposition::Corrupt,
        });
    }

    let status = if has_error { "corrupt" } else { "active" };
    let photo_id = if let Some(ref rem) = removal {
        tx.execute(
            "UPDATE photos SET file_path = ?1, file_hash = ?2, import_batch_id = ?3, status = ?4 WHERE photo_id = ?5",
            params![path_str, file_hash, batch_id, status, rem.photo_id],
        )?;
        rem.photo_id
    } else {
        tx.execute(
            "INSERT INTO photos (file_path, file_hash, imported_at, import_batch_id, status) VALUES (?1, ?2, ?3, ?4, ?5)",
            params![path_str, file_hash, now, batch_id, status],
        )?;
        tx.last_insert_rowid()
    };

    let valid: Vec<_> = results
        .into_iter()
        .filter(|r| r.has_face && r.embedding.is_some())
        .collect();

    if valid.is_empty() {
        if let Some(ref rem) = removal {
            remap_staging_references(&tx, rem, Some(photo_id), None, None)?;
        }
        add_event_log(
            &tx,
            if force_reprocess {
                "photo_force_rescanned"
            } else {
                "video_ingested"
            },
            "system",
            "photo",
            photo_id,
            &json!({"reason": "video_frame_sampling", "file_path": path_str}),
            None,
            Some(&json!({"faces_detected": 0})),
            batch_id,
        )?;
        tx.commit()?;
        return Ok(IngestResult {
            photo_id: Some(photo_id),
            photo_status: Some(status.to_string()),
            disposition: if has_error {
                IngestDisposition::Corrupt
            } else {
                IngestDisposition::Ingested
            },
        });
    }

    let mv = get_or_create_model_version(&tx, 512, MODEL_VERSION_TAG)?;
    let mut active_subs = load_active_subclusters_with_exemplars(&tx, Some(mv))?;
    for r in &valid {
        let vec = r.embedding.as_ref().unwrap();
        tx.execute(
            "INSERT INTO embeddings (vector, dim, model_version_id) VALUES (?1, ?2, ?3)",
            params![vec_to_bytes(vec), vec.len() as i64, mv],
        )?;
        let eid = tx.last_insert_rowid();
        tx.execute(
            "INSERT INTO faces (photo_id, bbox_x, bbox_y, bbox_w, bbox_h, detection_confidence, quality_score, pose_yaw, pose_pitch, embedding_id, model_version_id, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)",
            params![
                photo_id,
                r.bbox[0] as f64,
                r.bbox[1] as f64,
                (r.bbox[2] - r.bbox[0]) as f64,
                (r.bbox[3] - r.bbox[1]) as f64,
                r.det_score as f64,
                if r.quality_score > 0.0 { r.quality_score as f64 } else { 1.0 },
                r.pose_yaw.map(|v| v as f64),
                r.pose_pitch.map(|v| v as f64),
                eid,
                mv,
                now,
            ],
        )?;
        let fid = tx.last_insert_rowid();
        let assign = assign_face_to_subclusters(&tx, fid, photo_id, vec, &mut active_subs, 0.08, 1.5)?;
        if let Some(ts) = r.timestamp_sec {
            if let Ok(mut stmt) = tx.prepare(
                "SELECT staging_id, payload_json FROM staging_items
                 WHERE representative_face_id = ?1 AND resolution IS NULL",
            ) {
                let rows: Vec<(i64, String)> = stmt
                    .query_map(params![fid], |row| Ok((row.get(0)?, row.get(1)?)))
                    .ok()
                    .into_iter()
                    .flatten()
                    .flatten()
                    .collect();
                for (sid, pstr) in rows {
                    let mut pval: Value =
                        serde_json::from_str(&pstr).unwrap_or_else(|_| json!({}));
                    if let Some(obj) = pval.as_object_mut() {
                        obj.insert("frame_timestamp".to_string(), json!(ts));
                    }
                    let _ = tx.execute(
                        "UPDATE staging_items SET payload_json = ?1 WHERE staging_id = ?2",
                        params![serde_json::to_string(&pval).unwrap_or(pstr), sid],
                    );
                }
            }
        }
        if let Some(ref rem) = removal {
            remap_staging_references(&tx, rem, Some(photo_id), Some(fid), Some(assign.subcluster_id))?;
        }
    }

    let rebuilt = if let Some(ref rem) = removal {
        rebuild_subclusters(&tx, &rem.affected_subcluster_ids)?
    } else {
        Vec::new()
    };
    add_event_log(
        &tx,
        if force_reprocess {
            "photo_force_rescanned"
        } else {
            "video_ingested"
        },
        "system",
        "photo",
        photo_id,
        &json!({"reason": "video_frame_sampling", "file_path": path_str}),
        None,
        Some(&json!({"faces_detected": valid.len(), "rebuilt_subcluster_ids": rebuilt})),
        batch_id,
    )?;

    tx.commit()?;
    Ok(IngestResult {
        photo_id: Some(photo_id),
        photo_status: Some("active".to_string()),
        disposition: IngestDisposition::Ingested,
    })
}

/// Multi-sample enrollment matching `EnrollmentService.enroll_person`.
pub fn enroll_person_tx(
    conn: &mut Connection,
    mut engines: Option<&mut EnginePair>,
    name: Option<&str>,
    sample_paths: &[String],
    face_ids: &[i64],
    person_id: Option<i64>,
) -> ApiResult<(i64, String, usize, i64)> {
    let now = utc_now_str();
    let tx = conn.transaction()?;

    let (pid, display_name) = if let Some(existing_pid) = person_id {
        let cur_name: Option<String> = tx
            .query_row(
                "SELECT display_name FROM persons WHERE person_id = ?1",
                params![existing_pid],
                |r| r.get(0),
            )
            .optional()?;
        let Some(cur_name) = cur_name else {
            return Err(ApiError::NotFound(format!(
                "Person with ID {existing_pid} not found"
            )));
        };
        if let Some(new_name) = name.filter(|s| !s.trim().is_empty()) {
            tx.execute(
                "UPDATE persons SET display_name = ?1 WHERE person_id = ?2",
                params![new_name.trim(), existing_pid],
            )?;
            (existing_pid, new_name.trim().to_string())
        } else {
            (existing_pid, cur_name)
        }
    } else {
        let clean = name.unwrap_or("").trim();
        if clean.is_empty() {
            return Err(ApiError::Validation(
                "Person name is required for new enrollment".to_string(),
            ));
        }
        let dup: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM persons WHERE display_name = ?1 AND status = 'active')",
            params![clean],
            |r| r.get(0),
        )?;
        if dup {
            return Err(ApiError::Validation(format!(
                "Person with name '{clean}' already exists"
            )));
        }
        tx.execute(
            "INSERT INTO persons (display_name, status, created_at) VALUES (?1, 'active', ?2)",
            params![clean, now],
        )?;
        (tx.last_insert_rowid(), clean.to_string())
    };

    let mv = get_or_create_model_version(&tx, 512, MODEL_VERSION_TAG)?;
    let mut enrolled_face_ids = Vec::new();
    let mut enrolled_vectors = Vec::new();

    for &fid in face_ids {
        if let Ok(Some(blob)) = tx
            .query_row(
                "SELECT e.vector FROM faces f JOIN embeddings e ON e.embedding_id = f.embedding_id WHERE f.face_id = ?1",
                params![fid],
                |r| r.get::<_, Vec<u8>>(0),
            )
            .optional()
        {
            let v = l2_normalize(&bytes_to_vec(&blob));
            if !v.is_empty() {
                enrolled_face_ids.push(fid);
                enrolled_vectors.push(v);
            }
        }
    }

    if !sample_paths.is_empty() {
        if let Some(ref mut pair) = engines {
            let dest_dir = home_dir().join(".facevault/samples").join(pid.to_string());
            fs::create_dir_all(&dest_dir)?;
            for sp in sample_paths {
                let src = Path::new(sp);
                if !src.is_file() {
                    continue;
                }
                let dest = dest_dir.join(src.file_name().unwrap_or_default());
                fs::copy(src, &dest)?;
                let Some(primary) = pair.face.analyze_image_primary(&dest)? else {
                    continue;
                };
                let Some(vec) = primary.embedding else {
                    continue;
                };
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
                let norm_vec = l2_normalize(&vec);
                tx.execute(
                    "INSERT INTO embeddings (vector, dim, model_version_id) VALUES (?1, ?2, ?3)",
                    params![vec_to_bytes(&norm_vec), norm_vec.len() as i64, mv],
                )?;
                let eid = tx.last_insert_rowid();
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
                        eid,
                        mv,
                        now,
                    ],
                )?;
                let fid = tx.last_insert_rowid();
                enrolled_face_ids.push(fid);
                enrolled_vectors.push(norm_vec);
            }
        }
    }

    if enrolled_face_ids.is_empty() {
        return Err(ApiError::Validation(
            "No valid faces could be extracted or found from the provided samples".to_string(),
        ));
    }

    let existing_primary: Option<i64> = tx
        .query_row(
            "SELECT primary_subcluster_id FROM persons WHERE person_id = ?1",
            params![pid],
            |r| r.get(0),
        )
        .optional()?
        .flatten();

    let primary_sub_id = if let Some(sub_id) = existing_primary {
        let ex_json: String = tx
            .query_row(
                "SELECT COALESCE(exemplar_face_ids, '[]') FROM subclusters WHERE subcluster_id = ?1",
                params![sub_id],
                |r| r.get(0),
            )
            .unwrap_or_else(|_| "[]".to_string());
        let mut combined: Vec<i64> = serde_json::from_str(&ex_json).unwrap_or_default();
        let mut all_vecs = enrolled_vectors.clone();
        for &efid in &combined {
            if !enrolled_face_ids.contains(&efid) {
                if let Ok(Some(blob)) = tx
                    .query_row(
                        "SELECT e.vector FROM faces f JOIN embeddings e ON e.embedding_id = f.embedding_id WHERE f.face_id = ?1",
                        params![efid],
                        |r| r.get::<_, Vec<u8>>(0),
                    )
                    .optional()
                {
                    let v = l2_normalize(&bytes_to_vec(&blob));
                    if !v.is_empty() {
                        all_vecs.push(v);
                    }
                }
            }
        }
        for &fid in &enrolled_face_ids {
            if !combined.contains(&fid) {
                combined.push(fid);
            }
        }
        let centroid = mean_normalized_vector(&all_vecs).map(|v| vec_to_bytes(&v));
        tx.execute(
            "UPDATE subclusters SET exemplar_face_ids = ?1, centroid_vector = ?2, member_count = ?3, updated_at = ?4 WHERE subcluster_id = ?5",
            params![serde_json::to_string(&combined)?, centroid, combined.len() as i64, now, sub_id],
        )?;
        sub_id
    } else {
        let centroid = mean_normalized_vector(&enrolled_vectors).map(|v| vec_to_bytes(&v));
        tx.execute(
            "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, intra_mean, intra_std, status, created_at, updated_at)
             VALUES (?1, ?2, ?3, ?4, 0.0, 0.0, 'active', ?5, ?5)",
            params![pid, serde_json::to_string(&enrolled_face_ids)?, centroid, enrolled_face_ids.len() as i64, now],
        )?;
        let new_sub = tx.last_insert_rowid();
        tx.execute(
            "UPDATE persons SET primary_subcluster_id = ?1 WHERE person_id = ?2",
            params![new_sub, pid],
        )?;
        new_sub
    };

    for &fid in &enrolled_face_ids {
        tx.execute(
            "INSERT OR IGNORE INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
             VALUES (?1, ?2, 0.0, 'anchor_enrollment', ?3)",
            params![primary_sub_id, fid, now],
        )?;
    }

    add_event_log(
        &tx,
        "person_enrolled",
        "user",
        "person",
        pid,
        &json!({"samples_count": enrolled_face_ids.len()}),
        None,
        Some(&json!({
            "person_id": pid,
            "display_name": display_name,
            "primary_subcluster_id": primary_sub_id,
            "exemplar_count": enrolled_face_ids.len(),
        })),
        None,
    )?;
    tx.commit()?;

    Ok((pid, display_name, enrolled_face_ids.len(), primary_sub_id))
}

/// Vectorized Tier 1 (<=0.35 auto-merge) + Tier 2 (<=0.45 suggestion) retroactive matcher.
pub fn run_retroactive_match(
    conn: &mut Connection,
    person_id: i64,
    tier1: f32,
    tier2: f32,
) -> ApiResult<(Vec<i64>, Vec<i64>, usize)> {
    let tx = conn.transaction()?;
    let person_row: Option<(String, Option<i64>)> = tx
        .query_row(
            "SELECT COALESCE(display_name, ''), primary_subcluster_id FROM persons WHERE person_id = ?1",
            params![person_id],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?;
    let Some((display_name, Some(primary_sub_id))) = person_row else {
        return Ok((Vec::new(), Vec::new(), 0));
    };

    let sub_row: Option<(Option<Vec<u8>>, Option<String>)> = tx
        .query_row(
            "SELECT centroid_vector, exemplar_face_ids FROM subclusters WHERE subcluster_id = ?1",
            params![primary_sub_id],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?;
    let Some((Some(cblob), ex_json)) = sub_row else {
        return Ok((Vec::new(), Vec::new(), 0));
    };

    let mut person_vecs = vec![l2_normalize(&bytes_to_vec(&cblob))];
    if let Some(ej) = ex_json {
        if let Ok(fids) = serde_json::from_str::<Vec<i64>>(&ej) {
            for fid in fids {
                if let Ok(Some(blob)) = tx
                    .query_row(
                        "SELECT e.vector FROM faces f JOIN embeddings e ON e.embedding_id = f.embedding_id WHERE f.face_id = ?1",
                        params![fid],
                        |r| r.get::<_, Vec<u8>>(0),
                    )
                    .optional()
                {
                    let v = l2_normalize(&bytes_to_vec(&blob));
                    if !v.is_empty() {
                        person_vecs.push(v);
                    }
                }
            }
        }
    }

    let candidates: Vec<(i64, Vec<u8>, i64, Option<String>)> = {
        let mut stmt = tx.prepare(
            "SELECT subcluster_id, centroid_vector, COALESCE(member_count, 0), exemplar_face_ids
             FROM subclusters
             WHERE person_id IS NULL AND status IN ('active', 'unidentified') AND centroid_vector IS NOT NULL",
        )?;
        stmt.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)))?
            .filter_map(Result::ok)
            .collect()
    };

    let total_scanned = candidates.len();
    let mut auto_merged = Vec::new();
    let mut suggested = Vec::new();
    let now = utc_now_str();
    let mut planner = StagingAllocationService::new(&tx, None);
    let mut alloc_op_ids: Vec<String> = Vec::new();

    for (sub_id, cbytes, mcount, ex_json) in candidates {
        let cvec = l2_normalize(&bytes_to_vec(&cbytes));
        let min_dist = person_vecs
            .iter()
            .map(|pv| cosine_distance(pv, &cvec))
            .fold(1.0f32, f32::min);

        if min_dist <= tier1 {
            tx.execute(
                "UPDATE subclusters SET person_id = ?1, status = 'active', updated_at = ?2 WHERE subcluster_id = ?3",
                params![person_id, now, sub_id],
            )?;
            assign_subcluster_faces_to_person(&tx, sub_id, person_id, "retroactive_auto_merge", "auto")?;
            tx.execute(
                "UPDATE staging_items
                 SET resolution = ?1, resolved_at = ?2, review_state = 'resolved'
                 WHERE subcluster_id = ?3 AND resolution IS NULL AND item_type = 'unidentified_group'",
                params![format!("auto_assigned:{person_id}"), now, sub_id],
            )?;
            let allocs = planner.allocate_group(sub_id, person_id);
            for a in allocs {
                if a.error.is_none() {
                    if let Some(oid) = a.operation_id {
                        alloc_op_ids.push(oid);
                    }
                }
            }
            auto_merged.push(sub_id);
        } else if min_dist <= tier2 {
            let payload = json!({
                "target_person_id": person_id,
                "target_person_name": display_name,
                "distance": (min_dist * 10000.0).round() / 10000.0,
                "similarity_percentage": (((1.0 - min_dist) * 1000.0).round() / 10.0),
                "member_count": mcount,
                "reason": "tiered_retroactive_match",
            });
            let rep_face: Option<i64> = ex_json
                .as_deref()
                .and_then(|s| serde_json::from_str::<Vec<i64>>(s).ok())
                .and_then(|v| v.first().copied())
                .or_else(|| {
                    tx.query_row(
                        "SELECT face_id FROM subcluster_members WHERE subcluster_id = ?1 LIMIT 1",
                        params![sub_id],
                        |r| r.get(0),
                    )
                    .optional()
                    .ok()
                    .flatten()
                });
            let existing_stg: Option<i64> = tx
                .query_row(
                    "SELECT staging_id FROM staging_items WHERE subcluster_id = ?1 AND item_type = 'merge_suggestion' AND review_state = 'pending' LIMIT 1",
                    params![sub_id],
                    |r| r.get(0),
                )
                .optional()?;
            if let Some(sid) = existing_stg {
                tx.execute(
                    "UPDATE staging_items SET payload_json = ?1, representative_face_id = COALESCE(representative_face_id, ?2) WHERE staging_id = ?3",
                    params![serde_json::to_string(&payload)?, rep_face, sid],
                )?;
            } else {
                tx.execute(
                    "INSERT INTO staging_items (item_type, payload_json, created_at, subcluster_id, representative_face_id, review_state)
                     VALUES ('merge_suggestion', ?1, ?2, ?3, ?4, 'pending')",
                    params![serde_json::to_string(&payload)?, now, sub_id, rep_face],
                )?;
            }
            suggested.push(sub_id);
        }
    }

    add_event_log(
        &tx,
        "retroactive_scan_completed",
        "system",
        "person",
        person_id,
        &json!({"tier1_threshold": tier1, "tier2_threshold": tier2}),
        None,
        Some(&json!({
            "auto_merged_count": auto_merged.len(),
            "auto_merged_ids": auto_merged,
            "suggested_count": suggested.len(),
            "suggested_ids": suggested,
        })),
        None,
    )?;
    let mut journal = planner.into_journal();
    if let Err(err) = tx.commit() {
        journal.rollback();
        return Err(err.into());
    }
    if !alloc_op_ids.is_empty() {
        journal.complete(&alloc_op_ids);
    }
    Ok((auto_merged, suggested, total_scanned))
}

pub fn assign_subcluster_faces_to_person(
    conn: &Connection,
    subcluster_id: i64,
    person_id: i64,
    method: &str,
    authority: &str,
) -> ApiResult<()> {
    let pairs: Vec<(i64, i64)> = {
        let mut stmt = conn.prepare(
            "SELECT f.face_id, f.photo_id
             FROM subcluster_members sm
             JOIN faces f ON f.face_id = sm.face_id
             WHERE sm.subcluster_id = ?1 AND f.photo_id IS NOT NULL",
        )?;
        stmt.query_map(params![subcluster_id], |r| Ok((r.get(0)?, r.get(1)?)))?
            .filter_map(Result::ok)
            .collect()
    };
    for (fid, pid) in pairs {
        let exists: bool = conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM photo_identity_assignments WHERE photo_id = ?1 AND person_id = ?2 AND face_id = ?3)",
            params![pid, person_id, fid],
            |r| r.get(0),
        )?;
        if !exists {
            conn.execute(
                "INSERT INTO photo_identity_assignments (photo_id, person_id, evidence_type, face_id, assignment_method, authority)
                 VALUES (?1, ?2, 'face', ?3, ?4, ?5)",
                params![pid, person_id, fid, method, authority],
            )?;
        }
    }
    Ok(())
}

/// Refinement candidate discovery + DBSCAN clustering + staging suggestions.
pub fn run_refinement_job(
    conn: &mut Connection,
    max_candidates: usize,
    request_id: Option<&str>,
    since_unix: Option<f64>,
) -> ApiResult<(String, usize)> {
    let job_id = uuid::Uuid::new_v4().to_string();
    let now = utc_now_str();

    // 1. Collect candidates
    let mut candidate_ids: HashSet<i64> = HashSet::new();
    {
        let mut stmt = conn.prepare("SELECT payload_json FROM staging_items WHERE resolution IS NULL")?;
        for pj in stmt.query_map([], |r| r.get::<_, String>(0))?.flatten() {
            if let Ok(val) = serde_json::from_str::<Value>(&pj) {
                if let Some(fid) = val.get("face_id").and_then(|v| v.as_i64()) {
                    candidate_ids.insert(fid);
                }
            }
        }
    }
    if let Some(ts) = since_unix {
        if let Some(dt) = chrono::DateTime::from_timestamp(ts as i64, 0) {
            let cutoff = dt.format("%Y-%m-%d %H:%M:%S%.6f").to_string();
            let mut stmt = conn.prepare("SELECT face_id FROM faces WHERE created_at > ?1")?;
            for fid in stmt.query_map(params![cutoff], |r| r.get::<_, i64>(0))?.flatten() {
                candidate_ids.insert(fid);
            }
        }
    }

    let mut stds: Vec<f64> = {
        let mut stmt = conn.prepare("SELECT intra_std FROM subclusters WHERE intra_std IS NOT NULL")?;
        stmt.query_map([], |r| r.get::<_, f64>(0))?.flatten().collect()
    };
    if !stds.is_empty() {
        stds.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        let idx = ((stds.len() - 1) as f64 * 0.9).floor() as usize;
        let p90 = stds[idx];
        let mut stmt = conn.prepare(
            "SELECT exemplar_face_ids FROM subclusters WHERE intra_std >= ?1 AND status = 'active'",
        )?;
        for ej in stmt.query_map(params![p90], |r| r.get::<_, Option<String>>(0))?.flatten().flatten() {
            if let Ok(ids) = serde_json::from_str::<Vec<i64>>(&ej) {
                for fid in ids {
                    candidate_ids.insert(fid);
                }
            }
        }
    }

    let capped: Vec<i64> = candidate_ids.into_iter().take(max_candidates.min(5000)).collect();
    let mut embeddings: HashMap<i64, Vec<f32>> = HashMap::new();
    for fid in capped {
        if let Ok(Some(blob)) = conn
            .query_row(
                "SELECT e.vector FROM faces f JOIN embeddings e ON e.embedding_id = f.embedding_id WHERE f.face_id = ?1",
                params![fid],
                |r| r.get::<_, Vec<u8>>(0),
            )
            .optional()
        {
            let v = bytes_to_vec(&blob);
            if !v.is_empty() {
                embeddings.insert(fid, v);
            }
        }
    }

    let total = embeddings.len();
    conn.execute(
        "INSERT INTO background_jobs (job_id, job_type, status, progress, payload_json, request_id, created_at, started_at)
         VALUES (?1, 'refinement', 'running', 0.0, ?2, ?3, ?4, ?4)",
        params![job_id, format!("{{\"candidate_count\": {total}}}"), request_id, now],
    )?;

    let clusters = run_dbscan_refinement(&embeddings);

    let tx = conn.transaction()?;
    let mut clusters_by_source: HashMap<(i64, i64), Vec<Vec<i64>>> = HashMap::new();
    for cluster in &clusters {
        if cluster.len() < 2 {
            continue;
        }
        let mut sub_ids = HashSet::new();
        let mut memberships_by_source: HashMap<(i64, i64), Vec<i64>> = HashMap::new();
        for &fid in cluster {
            let mut stmt = tx.prepare(
                "SELECT sm.subcluster_id, s.person_id
                 FROM subcluster_members sm
                 JOIN subclusters s ON s.subcluster_id = sm.subcluster_id
                 WHERE sm.face_id = ?1",
            )?;
            for row in stmt.query_map(params![fid], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, Option<i64>>(1)?)))?.flatten() {
                sub_ids.insert(row.0);
                if let Some(pid) = row.1 {
                    memberships_by_source.entry((pid, row.0)).or_default().push(fid);
                }
            }
        }
        let mut person_ids: Vec<i64> = memberships_by_source.keys().map(|(pid, _)| *pid).collect();
        person_ids.sort_unstable();
        person_ids.dedup();

        if person_ids.len() > 1 {
            let (p1, p2) = (person_ids[0], person_ids[1]);
            let mut already = false;
            {
                let mut stmt = tx.prepare("SELECT payload_json FROM staging_items WHERE item_type = 'suggested_person_merge'")?;
                for pj in stmt.query_map([], |r| r.get::<_, String>(0))?.flatten() {
                    if let Ok(v) = serde_json::from_str::<Value>(&pj) {
                        let a = v.get("person_id_1").and_then(|x| x.as_i64());
                        let b = v.get("person_id_2").and_then(|x| x.as_i64());
                        if (a == Some(p1) && b == Some(p2)) || (a == Some(p2) && b == Some(p1)) {
                            already = true;
                            break;
                        }
                    }
                }
            }
            if !already {
                tx.execute(
                    "INSERT INTO staging_items (item_type, payload_json, created_at, review_state)
                     VALUES ('suggested_person_merge', ?1, ?2, 'open')",
                    params![serde_json::to_string(&json!({"person_id_1": p1, "person_id_2": p2}))?, now],
                )?;
            }
        }

        for (src, mut fids) in memberships_by_source {
            fids.sort_unstable();
            clusters_by_source.entry(src).or_default().push(fids);
        }
    }

    for ((pid, src_sub), parts) in clusters_by_source {
        let mut distinct: Vec<Vec<i64>> = parts.into_iter().filter(|p| p.len() >= 2).collect();
        distinct.sort();
        distinct.dedup();
        if distinct.len() < 2 {
            continue;
        }
        let payload = json!({
            "person_id": pid,
            "proposed_clusters": distinct,
            "source_subcluster_id": src_sub,
        });
        let expected = serde_json::to_string(&payload)?;
        let dup: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM staging_items WHERE item_type = 'suggested_split' AND resolution IS NULL AND payload_json = ?1)",
            params![expected],
            |r| r.get(0),
        )?;
        if !dup {
            tx.execute(
                "INSERT INTO staging_items (item_type, payload_json, created_at, review_state)
                 VALUES ('suggested_split', ?1, ?2, 'open')",
                params![expected, now],
            )?;
        }
    }

    let done_ts = utc_now_str();
    tx.execute(
        "UPDATE background_jobs SET status = 'completed', progress = 1.0, completed_at = ?1 WHERE job_id = ?2",
        params![done_ts, job_id],
    )?;
    tx.commit()?;

    Ok((job_id, total))
}

#[derive(Clone, Debug)]
pub struct UndoResult {
    pub event_id: i64,
    pub restored: bool,
    pub status: String,
    pub message: String,
}

pub fn undo_event(conn: &Connection, event_id: i64) -> ApiResult<UndoResult> {
    let row: Option<(String, i64, Option<String>, Option<String>, Option<String>)> = conn
        .query_row(
            "SELECT target_type, target_id, before_state, after_state, batch_id FROM event_log WHERE event_id = ?1",
            params![event_id],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?)),
        )
        .optional()?;
    let Some((target_type, target_id, before_state, after_state, batch_id)) = row else {
        return Ok(UndoResult {
            event_id,
            restored: false,
            status: "not_found".to_string(),
            message: format!("Event log entry not found: {event_id}"),
        });
    };

    let already: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM event_log WHERE event_type = 'person_merge_reverted' AND (trigger_reason LIKE ?1 OR trigger_reason LIKE ?2))",
        params![
            format!("%\"event_id\": {event_id}%"),
            format!("%\"event_id\":{event_id}%"),
        ],
        |r| r.get(0),
    )?;
    if already {
        return Ok(UndoResult {
            event_id,
            restored: false,
            status: "already_reverted".to_string(),
            message: format!("Event {event_id} was already reverted"),
        });
    }

    let Some(before_raw) = before_state else {
        return Err(ApiError::Validation(format!(
            "Event {event_id} has no before_state"
        )));
    };
    let before: Value = serde_json::from_str(&before_raw)
        .map_err(|_| ApiError::Validation(format!("Invalid before_state for event {event_id}")))?;

    match target_type.as_str() {
        "person" => {
            let exists: bool = conn.query_row(
                "SELECT EXISTS(SELECT 1 FROM persons WHERE person_id = ?1)",
                params![target_id],
                |r| r.get(0),
            )?;
            if !exists {
                return Err(ApiError::Validation(format!("Person not found: {target_id}")));
            }
            if let Some(obj) = before.as_object() {
                if let Some(v) = obj.get("display_name") {
                    conn.execute(
                        "UPDATE persons SET display_name = ?1 WHERE person_id = ?2",
                        params![v.as_str(), target_id],
                    )?;
                }
                if let Some(v) = obj.get("status") {
                    conn.execute(
                        "UPDATE persons SET status = ?1 WHERE person_id = ?2",
                        params![v.as_str(), target_id],
                    )?;
                }
                if let Some(v) = obj.get("primary_subcluster_id") {
                    conn.execute(
                        "UPDATE persons SET primary_subcluster_id = ?1 WHERE person_id = ?2",
                        params![v.as_i64(), target_id],
                    )?;
                }
                if let Some(v) = obj.get("custom_threshold") {
                    conn.execute(
                        "UPDATE persons SET custom_threshold = ?1 WHERE person_id = ?2",
                        params![v.as_f64(), target_id],
                    )?;
                }
                if let Some(v) = obj.get("dynamic_threshold") {
                    conn.execute(
                        "UPDATE persons SET dynamic_threshold = ?1 WHERE person_id = ?2",
                        params![v.as_f64(), target_id],
                    )?;
                }
                if let Some(sub_map) = obj.get("subcluster_person_ids").and_then(|v| v.as_object()) {
                    for (sid_str, pid_val) in sub_map {
                        if let Ok(sid) = sid_str.parse::<i64>() {
                            conn.execute(
                                "UPDATE subclusters SET person_id = ?1 WHERE subcluster_id = ?2",
                                params![pid_val.as_i64(), sid],
                            )?;
                        }
                    }
                }
            }
            // Restore physical files moved during merge/delete if recorded in after_state.moved_files
            if let Some(after_val) = after_state
                .as_deref()
                .and_then(|s| serde_json::from_str::<Value>(s).ok())
            {
                if let Some(unlinked) = after_val
                    .get("unlinked_subclusters")
                    .and_then(|v| v.as_array())
                {
                    for sid_v in unlinked {
                        if let Some(sid) = sid_v.as_i64() {
                            let _ = conn.execute(
                                "UPDATE subclusters SET person_id = ?1 WHERE subcluster_id = ?2",
                                params![target_id, sid],
                            );
                        }
                    }
                }
                if let Some(moved) = after_val.get("moved_files").and_then(|v| v.as_array()) {
                    for pair in moved.iter().rev() {
                        let Some(arr) = pair.as_array() else { continue };
                        let (Some(old_s), Some(new_s)) = (
                            arr.first().and_then(|v| v.as_str()),
                            arr.get(1).and_then(|v| v.as_str()),
                        ) else {
                            continue;
                        };
                        let old_p = Path::new(old_s);
                        let new_p = Path::new(new_s);
                        if new_p.is_file() && !old_p.exists() {
                            if move_file_cross_fs(new_p, old_p).is_ok() {
                                let _ = conn.execute(
                                    "UPDATE photo_locations SET path = ?1, person_id = ?2 WHERE path = ?3",
                                    params![old_s, target_id, new_s],
                                );
                                let _ = conn.execute(
                                    "UPDATE photos SET file_path = ?1 WHERE file_path = ?2",
                                    params![old_s, new_s],
                                );
                            }
                        }
                    }
                }
            }
        }
        "subcluster" => {
            let exists: bool = conn.query_row(
                "SELECT EXISTS(SELECT 1 FROM subclusters WHERE subcluster_id = ?1)",
                params![target_id],
                |r| r.get(0),
            )?;
            if !exists {
                return Err(ApiError::Validation(format!("Subcluster not found: {target_id}")));
            }
            if let Some(obj) = before.as_object() {
                if let Some(v) = obj.get("person_id") {
                    conn.execute(
                        "UPDATE subclusters SET person_id = ?1 WHERE subcluster_id = ?2",
                        params![v.as_i64(), target_id],
                    )?;
                }
            }
        }
        "event_log" => {}
        "photo" => {
            let row: Option<(String, String)> = conn
                .query_row(
                    "SELECT file_path, file_hash FROM photos WHERE photo_id = ?1",
                    params![target_id],
                    |r| Ok((r.get(0)?, r.get(1)?)),
                )
                .optional()?;
            let Some((current_path, photo_hash)) = row else {
                return Ok(UndoResult {
                    event_id,
                    restored: false,
                    status: "filesystem_conflict".to_string(),
                    message: format!("Photo not found: {target_id}"),
                });
            };
            let after: Value = after_state
                .as_deref()
                .and_then(|s| serde_json::from_str(s).ok())
                .unwrap_or_else(|| json!({}));
            let expected = after.get("file_path").and_then(|v| v.as_str()).unwrap_or("");
            let original = before.get("file_path").and_then(|v| v.as_str()).unwrap_or("");
            let exp_path = Path::new(expected);
            let orig_path = Path::new(original);
            if expected.is_empty() || original.is_empty() || Path::new(&current_path) != exp_path || !exp_path.is_file() {
                return Ok(UndoResult {
                    event_id,
                    restored: false,
                    status: "filesystem_conflict".to_string(),
                    message: format!("Filesystem changed for photo {target_id}; expected {expected}"),
                });
            }
            if !photo_hash.is_empty() && sha256_file(exp_path).ok().as_deref() != Some(photo_hash.as_str()) {
                return Ok(UndoResult {
                    event_id,
                    restored: false,
                    status: "filesystem_conflict".to_string(),
                    message: format!("Filesystem content changed for photo {target_id}"),
                });
            }
            if orig_path.exists() {
                return Ok(UndoResult {
                    event_id,
                    restored: false,
                    status: "filesystem_conflict".to_string(),
                    message: format!("Undo destination already exists: {original}"),
                });
            }
            if let Err(err) = move_file_cross_fs(exp_path, orig_path) {
                return Ok(UndoResult {
                    event_id,
                    restored: false,
                    status: "filesystem_conflict".to_string(),
                    message: err.to_string(),
                });
            }
            conn.execute(
                "UPDATE photos SET file_path = ?1 WHERE photo_id = ?2",
                params![original, target_id],
            )?;
        }
        "config" => {
            if let Some(obj) = before.as_object() {
                let cfg = ConfigStore::new(conn);
                for (k, v) in obj {
                    let s = match v {
                        Value::String(s) => s.clone(),
                        Value::Null => String::new(),
                        other => other.to_string(),
                    };
                    cfg.set(k, &s)?;
                }
            }
        }
        other => {
            return Err(ApiError::Validation(format!("Unsupported undo target: {other}")));
        }
    }

    add_event_log(
        conn,
        "person_merge_reverted",
        "user",
        "event_log",
        event_id,
        &json!({"action": "undo", "event_id": event_id}),
        Some(&json!({"event_id": event_id, "status": "applied"})),
        Some(&json!({"event_id": event_id, "status": "rolled_back"})),
        batch_id.as_deref(),
    )?;

    Ok(UndoResult {
        event_id,
        restored: true,
        status: "success".to_string(),
        message: format!("Event {event_id} reverted"),
    })
}

pub fn undo_batch(conn: &Connection, batch_id: &str) -> ApiResult<Vec<UndoResult>> {
    let event_ids: Vec<i64> = {
        let mut stmt = conn.prepare(
            "SELECT event_id FROM event_log WHERE batch_id = ?1 AND before_state IS NOT NULL ORDER BY event_id DESC",
        )?;
        stmt.query_map(params![batch_id], |r| r.get(0))?
            .filter_map(Result::ok)
            .collect()
    };
    if event_ids.is_empty() {
        return Ok(vec![UndoResult {
            event_id: 0,
            restored: false,
            status: "not_found".to_string(),
            message: format!("No reversible events found for batch: {batch_id}"),
        }]);
    }
    let mut results = Vec::new();
    for eid in event_ids {
        results.push(undo_event(conn, eid)?);
    }
    Ok(results)
}

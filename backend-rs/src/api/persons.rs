#![allow(unused_imports)]

use super::*;
use super::scan::path_sort_key;
use super::media::cleanup_copied_sample;

impl BackendApi {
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

}

pub(super) fn active_person_names(conn: &Connection, exclude_id: Option<i64>) -> ApiResult<Vec<String>> {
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

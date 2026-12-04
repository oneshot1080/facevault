#![allow(unused_imports)]

use super::*;
use super::media::refresh_video_staging_previews;

impl BackendApi {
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

}

pub(super) struct StagingRow {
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

pub(super) fn get_or_load_versioned_subs<'a>(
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
pub(super) fn consolidate_unidentified_staging(conn: &mut Connection) -> ApiResult<usize> {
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

pub(super) fn parse_staging_tags(tags_json: Option<&str>) -> Vec<String> {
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

pub(super) fn matches_staging_tags(tags_json: Option<&str>, requested: &HashSet<&str>, mode: &str) -> bool {
    let tags = parse_staging_tags(tags_json);
    let tag_set: HashSet<&str> = tags.iter().map(String::as_str).collect();
    if mode == "any" {
        requested.iter().any(|t| tag_set.contains(t))
    } else {
        requested.iter().all(|t| tag_set.contains(t))
    }
}

pub(super) fn build_staging_display_payload(conn: &Connection, item: &StagingRow) -> Value {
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

pub(super) fn delete_staging_preview(conn: &Connection, staging_id: i64, preview_path: Option<&str>) {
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

pub(super) fn resolve_person_from_resolution(conn: &Connection, resolution: &str) -> ApiResult<Option<i64>> {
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

pub(super) fn apply_suggested_split(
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

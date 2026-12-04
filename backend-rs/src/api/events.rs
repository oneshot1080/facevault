#![allow(unused_imports)]

use super::*;

impl BackendApi {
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

}

pub(super) struct EventRow {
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

pub(super) fn map_event_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<EventRow> {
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

pub(super) fn format_hhmm(ts: &str) -> String {
    if let Some(idx) = ts.find('T').or_else(|| ts.find(' ')) {
        let rest = &ts[idx + 1..];
        if rest.len() >= 5 {
            return rest[..5].to_string();
        }
    }
    "00:00".to_string()
}

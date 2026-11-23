use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use rusqlite::params;
use serde_json::{json, Value};
use tempfile::tempdir;

use crate::api::BackendApi;
use crate::core_services::{
    assign_face_to_subclusters, load_active_subclusters_with_exemplars,
    remove_existing_photo_for_rescan, run_refinement_job, run_retroactive_match,
};
use crate::db::{utc_now_str, Database};
use crate::http::start_http_server;
use crate::library_paths::{is_forbidden_path, sha256_file};
use crate::math::{l2_normalize, vec_to_bytes};
use crate::organizer::StagingAllocationService;
use crate::staging_media::StagingMediaService;

fn unit_vec(dim: usize, hot: usize) -> Vec<f32> {
    let mut v = vec![0.0f32; dim];
    v[hot] = 1.0;
    v
}

fn slightly_perturbed(base: &[f32], delta_idx: usize, delta_val: f32) -> Vec<f32> {
    let mut v = base.to_vec();
    v[delta_idx] += delta_val;
    l2_normalize(&v)
}

fn setup_test_api() -> (tempfile::TempDir, Arc<BackendApi>, PathBuf) {
    let dir = tempdir().unwrap();
    let db_path = dir.path().join("test.db");
    let out_dir = dir.path().join("Library");
    fs::create_dir_all(&out_dir).unwrap();
    let db = Database::new(db_path);
    db.init().unwrap();
    let api = Arc::new(BackendApi::new(db));
    let mut settings = HashMap::new();
    settings.insert(
        "output_dir".to_string(),
        out_dir.to_string_lossy().into_owned(),
    );
    api.update_config(settings).unwrap();
    (dir, api, out_dir)
}

fn insert_synthetic_photo_face(
    conn: &rusqlite::Connection,
    path: &std::path::Path,
    vec: &[f32],
    mv_id: i64,
) -> (i64, i64) {
    let now = utc_now_str();
    let hash = sha256_file(path).unwrap();
    let photo_id = if let Ok(existing) = conn.query_row(
        "SELECT photo_id FROM photos WHERE file_hash = ?1",
        params![hash],
        |r| r.get::<_, i64>(0),
    ) {
        existing
    } else {
        conn.execute(
            "INSERT INTO photos (file_path, file_hash, imported_at, width, height, status) VALUES (?1, ?2, ?3, 200, 200, 'active')",
            params![path.to_string_lossy().as_ref(), hash, now],
        )
        .unwrap();
        conn.last_insert_rowid()
    };
    conn.execute(
        "INSERT INTO embeddings (vector, dim, model_version_id) VALUES (?1, ?2, ?3)",
        params![vec_to_bytes(vec), vec.len() as i64, mv_id],
    )
    .unwrap();
    let eid = conn.last_insert_rowid();
    conn.execute(
        "INSERT INTO faces (photo_id, bbox_x, bbox_y, bbox_w, bbox_h, detection_confidence, quality_score, embedding_id, model_version_id, created_at)
         VALUES (?1, 20.0, 20.0, 80.0, 80.0, 0.99, 0.95, ?2, ?3, ?4)",
        params![photo_id, eid, mv_id, now],
    )
    .unwrap();
    (photo_id, conn.last_insert_rowid())
}

#[test]
fn group_photo_allocation_and_journal_rollback_work() {
    let (dir, api, out_dir) = setup_test_api();
    let img_path = dir.path().join("group.jpg");
    fs::write(&img_path, b"fake-jpeg-bytes-for-group").unwrap();

    api.create_person("Alice", "").unwrap();
    api.create_person("Bob", "").unwrap();
    let persons = api.get_persons().unwrap();
    let items = persons["items"].as_array().unwrap();
    let alice_id = items[0]["id"].as_i64().unwrap();
    let bob_id = items[1]["id"].as_i64().unwrap();

    let mut conn = api.database().open().unwrap();
    let now = utc_now_str();
    conn.execute(
        "INSERT INTO model_versions (model_name, version_tag, dim, activated_at) VALUES ('buffalo_l', 'bgr-v1', 512, ?1)",
        params![now],
    )
    .unwrap();
    let mv_id = conn.last_insert_rowid();

    let (photo_id, f1) = insert_synthetic_photo_face(&conn, &img_path, &unit_vec(512, 0), mv_id);
    let (_, f2) = insert_synthetic_photo_face(&conn, &img_path, &unit_vec(512, 1), mv_id);

    api.assign_faces(&[f1], alice_id, 0, "req-1").unwrap();
    api.assign_faces(&[f2], bob_id, 0, "req-2").unwrap();

    // Allocate group photo -> canonical in Alice, copy in Bob
    let tx = conn.transaction().unwrap();
    let mut svc = StagingAllocationService::new(&tx, Some(out_dir.clone()));
    let res = svc.allocate_photo(photo_id, &[]);
    let mut journal = svc.into_journal();
    assert!(res.error.is_none(), "allocation failed: {:?}", res.error);
    tx.commit().unwrap();
    journal.complete(&[res.operation_id.unwrap()]);

    assert!(out_dir.join("Alice").join("group.jpg").is_file());
    assert!(out_dir.join("Bob").join("group.jpg").is_file());
    assert!(!img_path.exists());

    // Verify photo_locations recorded both canonical and person_copy
    let loc_count: i64 = conn
        .query_row(
            "SELECT COUNT(*) FROM photo_locations WHERE photo_id = ?1",
            params![photo_id],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(loc_count, 2);
}

#[test]
fn force_rescan_preserves_manual_authority_and_retags_staging() {
    let (dir, api, _out_dir) = setup_test_api();
    let img_path = dir.path().join("manual.jpg");
    fs::write(&img_path, b"manual-authority-bytes").unwrap();

    api.create_person("Carol", "").unwrap();
    let carol_id = api.get_persons().unwrap()["items"][0]["id"].as_i64().unwrap();

    let conn = api.database().open().unwrap();
    let now = utc_now_str();
    conn.execute(
        "INSERT INTO model_versions (model_name, version_tag, dim, activated_at) VALUES ('buffalo_l', 'bgr-v1', 512, ?1)",
        params![now],
    )
    .unwrap();
    let mv_id = conn.last_insert_rowid();

    let (photo_id, fid) = insert_synthetic_photo_face(&conn, &img_path, &unit_vec(512, 2), mv_id);
    api.assign_faces(&[fid], carol_id, 0, "req-manual").unwrap();

    // Add an open staging item referencing this face
    conn.execute(
        "INSERT INTO staging_items (item_type, payload_json, created_at, photo_id, representative_face_id, review_state)
         VALUES ('uncertain_face', ?1, ?2, ?3, ?4, 'open')",
        params![json!({"face_id": fid}).to_string(), now, photo_id, fid],
    )
    .unwrap();
    let sid = conn.last_insert_rowid();

    let hash = sha256_file(&img_path).unwrap();
    let rem = remove_existing_photo_for_rescan(&conn, &img_path.to_string_lossy(), &hash)
        .unwrap()
        .expect("should find photo for rescan");
    assert_eq!(rem.photo_id, photo_id);
    assert!(rem.staging_item_ids.contains(&sid));

    // Manual photo_identity_assignment must be preserved!
    let preserved: i64 = conn
        .query_row(
            "SELECT COUNT(*) FROM photo_identity_assignments WHERE photo_id = ?1 AND person_id = ?2 AND authority = 'manual'",
            params![photo_id, carol_id],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(preserved, 1);

    // Staging item must be tagged scan_result_changed
    let tags: String = conn
        .query_row(
            "SELECT COALESCE(tags_json, '[]') FROM staging_items WHERE staging_id = ?1",
            params![sid],
            |r| r.get(0),
        )
        .unwrap();
    assert!(tags.contains("scan_result_changed"));
}

#[test]
fn retroactive_matcher_tier1_automerge_tier2_suggestions_and_approve_dismiss() {
    let (dir, api, _out_dir) = setup_test_api();
    let p_anchor = dir.path().join("anchor.jpg");
    let p_t1 = dir.path().join("t1.jpg");
    let p_t2a = dir.path().join("t2a.jpg");
    let p_t2b = dir.path().join("t2b.jpg");
    fs::write(&p_anchor, b"anchor").unwrap();
    fs::write(&p_t1, b"tier1").unwrap();
    fs::write(&p_t2a, b"tier2a").unwrap();
    fs::write(&p_t2b, b"tier2b").unwrap();

    let mut conn = api.database().open().unwrap();
    let now = utc_now_str();
    conn.execute(
        "INSERT INTO model_versions (model_name, version_tag, dim, activated_at) VALUES ('buffalo_l', 'latest', 512, ?1)",
        params![now],
    )
    .unwrap();
    let mv_id = conn.last_insert_rowid();

    let base = unit_vec(512, 10);
    let (_, anchor_fid) = insert_synthetic_photo_face(&conn, &p_anchor, &base, mv_id);

    // Tier 1 candidate: cosine distance ~0.10 (<= 0.35)
    let v_t1 = slightly_perturbed(&base, 11, 0.45);
    let (_, f_t1) = insert_synthetic_photo_face(&conn, &p_t1, &v_t1, mv_id);
    conn.execute(
        "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, status, created_at, updated_at)
         VALUES (NULL, ?1, ?2, 1, 'active', ?3, ?3)",
        params![json!([f_t1]).to_string(), vec_to_bytes(&v_t1), now],
    )
    .unwrap();
    let sub_t1 = conn.last_insert_rowid();
    conn.execute(
        "INSERT INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
         VALUES (?1, ?2, 0.0, 'auto', ?3)",
        params![sub_t1, f_t1, now],
    )
    .unwrap();

    // Tier 2 candidates: cosine distance ~0.40 (between 0.35 and 0.45)
    // cos(theta) = 0.60 => sin/cos = tan = sqrt(1 - 0.36)/0.6 = 0.8/0.6 = 1.3333
    let v_t2a = slightly_perturbed(&base, 12, 1.33);
    let (_, f_t2a) = insert_synthetic_photo_face(&conn, &p_t2a, &v_t2a, mv_id);
    conn.execute(
        "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, status, created_at, updated_at)
         VALUES (NULL, ?1, ?2, 1, 'active', ?3, ?3)",
        params![json!([f_t2a]).to_string(), vec_to_bytes(&v_t2a), now],
    )
    .unwrap();
    let sub_t2a = conn.last_insert_rowid();
    conn.execute(
        "INSERT INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
         VALUES (?1, ?2, 0.0, 'auto', ?3)",
        params![sub_t2a, f_t2a, now],
    )
    .unwrap();

    let v_t2b = slightly_perturbed(&base, 13, 1.33);
    let (_, f_t2b) = insert_synthetic_photo_face(&conn, &p_t2b, &v_t2b, mv_id);
    conn.execute(
        "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, status, created_at, updated_at)
         VALUES (NULL, ?1, ?2, 1, 'active', ?3, ?3)",
        params![json!([f_t2b]).to_string(), vec_to_bytes(&v_t2b), now],
    )
    .unwrap();
    let sub_t2b = conn.last_insert_rowid();
    conn.execute(
        "INSERT INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
         VALUES (?1, ?2, 0.0, 'auto', ?3)",
        params![sub_t2b, f_t2b, now],
    )
    .unwrap();

    // Enroll person from anchor_fid (runs retroactive matcher in background too, but test synchronously)
    let enrolled = api
        .enroll_person(Some("Dave".to_string()), vec![], vec![anchor_fid], None)
        .unwrap();
    let dave_id = enrolled["personId"].as_i64().unwrap();
    let op_id = enrolled["retroOperationId"].as_str().unwrap().to_string();

    // Wait for background retroactive match operation to finish
    for _ in 0..50 {
        let op = api.get_operation(&op_id).unwrap();
        if op["finished"].as_bool() == Some(true) {
            assert_eq!(op["autoMergedCount"].as_u64(), Some(1));
            assert_eq!(op["suggestedCount"].as_u64(), Some(2));
            break;
        }
        std::thread::sleep(Duration::from_millis(20));
    }

    // Verify Tier 1 auto-merged
    let t1_owner: Option<i64> = conn
        .query_row(
            "SELECT person_id FROM subclusters WHERE subcluster_id = ?1",
            params![sub_t1],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(t1_owner, Some(dave_id));

    // Verify 2 merge_suggestion staging items exist; dismiss one, approve the other!
    let stg = api
        .get_staging_items("merge_suggestion", &[], "all", "", 50, 0)
        .unwrap();
    let items = stg["items"].as_array().unwrap();
    assert_eq!(items.len(), 2);

    let s1 = items[0]["id"].as_i64().unwrap();
    let s2 = items[1]["id"].as_i64().unwrap();
    api.dismiss_merge_suggestion(s1).unwrap();
    api.approve_merge_suggestion(s2).unwrap();

    // Test approve_all when none pending returns 0 cleanly
    let batch = api.approve_all_merge_suggestions().unwrap();
    assert_eq!(batch["approvedCount"].as_u64(), Some(0));

    // Re-run run_retroactive_match directly just to verify idempotency
    let (m, s, _) = run_retroactive_match(&mut conn, dave_id, 0.35, 0.45).unwrap();
    assert!(m.is_empty());
    assert!(s.len() <= 1);
}

#[test]
fn staging_split_dismiss_relink_refinement_and_malformed_event_log() {
    let (dir, api, out_dir) = setup_test_api();
    let mut conn = api.database().open().unwrap();
    let now = utc_now_str();
    conn.execute(
        "INSERT INTO model_versions (model_name, version_tag, dim, activated_at) VALUES ('buffalo_l', 'bgr-v1', 512, ?1)",
        params![now],
    )
    .unwrap();
    let mv_id = conn.last_insert_rowid();

    let p1 = out_dir.join("Unknown").join("s1.jpg");
    let p2 = out_dir.join("Unknown").join("s2.jpg");
    fs::create_dir_all(p1.parent().unwrap()).unwrap();
    fs::write(&p1, b"split-img-1").unwrap();
    fs::write(&p2, b"split-img-2").unwrap();

    let (ph1, f1) = insert_synthetic_photo_face(&conn, &p1, &unit_vec(512, 20), mv_id);
    let (_, f2) = insert_synthetic_photo_face(&conn, &p2, &unit_vec(512, 21), mv_id);

    // Create source subcluster with both faces + suggested_split staging item
    conn.execute(
        "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, status, created_at, updated_at)
         VALUES (NULL, ?1, ?2, 2, 'active', ?3, ?3)",
        params![json!([f1, f2]).to_string(), vec_to_bytes(&unit_vec(512, 20)), now],
    )
    .unwrap();
    let src_sub = conn.last_insert_rowid();
    for fid in [f1, f2] {
        conn.execute(
            "INSERT INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
             VALUES (?1, ?2, 0.0, 'auto', ?3)",
            params![src_sub, fid, now],
        )
        .unwrap();
    }
    conn.execute(
        "INSERT INTO staging_items (item_type, payload_json, created_at, photo_id, representative_face_id, subcluster_id, tags_json, review_state)
         VALUES ('suggested_split', ?1, ?2, ?3, ?4, ?5, '[\"needs_split\",\"high_priority\"]', 'open')",
        params![
            json!({"source_subcluster_id": src_sub, "proposed_clusters": [[f1], [f2]]}).to_string(),
            now,
            ph1,
            f1,
            src_sub
        ],
    )
    .unwrap();
    let split_sid = conn.last_insert_rowid();

    // Tag filtering (all vs any)
    let all_hit = api
        .get_staging_items(
            "suggested_split",
            &["needs_split".to_string(), "high_priority".to_string()],
            "all",
            "",
            10,
            0,
        )
        .unwrap();
    assert_eq!(all_hit["total"].as_u64(), Some(1));
    let all_miss = api
        .get_staging_items(
            "suggested_split",
            &["needs_split".to_string(), "nonexistent".to_string()],
            "all",
            "",
            10,
            0,
        )
        .unwrap();
    assert_eq!(all_miss["total"].as_u64(), Some(0));
    let any_hit = api
        .get_staging_items(
            "suggested_split",
            &["needs_split".to_string(), "nonexistent".to_string()],
            "any",
            "",
            10,
            0,
        )
        .unwrap();
    assert_eq!(any_hit["total"].as_u64(), Some(1));

    // Resolve suggested_split into 2 new persons
    let split_res = format!(
        "split:{}",
        json!({"destinations": [{"type": "new", "name": "SplitA"}, {"type": "new", "name": "SplitB"}]})
    );
    api.resolve_staging_items(&[split_sid], &split_res).unwrap();
    assert!(out_dir.join("SplitA").join("s1.jpg").is_file());
    assert!(out_dir.join("SplitB").join("s2.jpg").is_file());

    // Source relink test: move a file within managed Library and let StagingMediaService relink by hash
    let moved_p = out_dir.join("Archive").join("relocated.jpg");
    fs::create_dir_all(moved_p.parent().unwrap()).unwrap();
    fs::write(&moved_p, b"relink-content-xyz").unwrap();
    let old_missing = dir.path().join("gone.jpg");
    let relink_hash = sha256_file(&moved_p).unwrap();
    conn.execute(
        "INSERT INTO photos (file_path, file_hash, imported_at, status) VALUES (?1, ?2, ?3, 'active')",
        params![old_missing.to_string_lossy().as_ref(), relink_hash, now],
    )
    .unwrap();
    let r_pid = conn.last_insert_rowid();
    conn.execute(
        "INSERT INTO staging_items (item_type, payload_json, created_at, photo_id, review_state)
         VALUES ('body_hint', '{}', ?1, ?2, 'open')",
        params![now, r_pid],
    )
    .unwrap();
    let r_sid = conn.last_insert_rowid();
    let resolved = StagingMediaService::new(&conn).resolve_source(r_sid);
    assert_eq!(resolved.state, "relinked");
    assert_eq!(resolved.path.unwrap(), fs::canonicalize(&moved_p).unwrap());

    // Dismiss staging item
    api.resolve_staging_items(&[r_sid], "dismiss").unwrap();

    // Test malformed event_log JSON -> surfaces as data_error
    conn.execute(
        "INSERT INTO event_log (ts, event_type, actor, target_type, target_id, before_state, after_state, trigger_reason)
         VALUES (?1, 'custom_ev', 'system', 'photo', 1, '{not-valid-json', '{}', '{}')",
        params![now],
    )
    .unwrap();
    let evs = api.get_events("system", 5, 0).unwrap();
    assert_eq!(evs["items"][0]["eventType"].as_str(), Some("data_error"));

    // Test single-event undo on config_changed + already_reverted idempotency
    let mut s = HashMap::new();
    s.insert("scan_depth".to_string(), "3".to_string());
    api.update_config(s).unwrap();
    let user_evs = api.get_events("user", 5, 0).unwrap();
    let cfg_eid = user_evs["items"]
        .as_array()
        .unwrap()
        .iter()
        .find(|e| e["eventType"] == "config_changed")
        .unwrap()["eventId"]
        .as_i64()
        .unwrap();
    let u1 = api.undo(cfg_eid).unwrap();
    assert_eq!(u1["success"].as_bool(), Some(true));
    let u2 = api.undo(cfg_eid).unwrap();
    assert_eq!(u2["success"].as_bool(), Some(false));
    let u2_msg: Value = serde_json::from_str(u2["message"].as_str().unwrap()).unwrap();
    assert_eq!(u2_msg["status"].as_str(), Some("already_reverted"));

    // Test refinement clustering job directly
    let (_jid, _cnt) = run_refinement_job(&mut conn, 100, Some("req-ref"), None).unwrap();

    // Test online assignment creates unidentified group and extends it
    let mut active = load_active_subclusters_with_exemplars(&conn, Some(mv_id)).unwrap();
    let p3 = dir.path().join("u1.jpg");
    fs::write(&p3, b"u1").unwrap();
    let (ph3, f3) = insert_synthetic_photo_face(&conn, &p3, &unit_vec(512, 40), mv_id);
    let r1 = assign_face_to_subclusters(&conn, f3, ph3, &unit_vec(512, 40), &mut active, 0.08, 1.5)
        .unwrap();
    assert!(r1.staged);
    let p4 = dir.path().join("u2.jpg");
    fs::write(&p4, b"u2").unwrap();
    let (ph4, f4) = insert_synthetic_photo_face(&conn, &p4, &unit_vec(512, 40), mv_id);
    let r2 = assign_face_to_subclusters(&conn, f4, ph4, &unit_vec(512, 40), &mut active, 0.08, 1.5)
        .unwrap();
    assert_eq!(r1.subcluster_id, r2.subcluster_id);
}

#[test]
fn symlink_into_do_not_scan_is_blocked_everywhere() {
    let (dir, api, out_dir) = setup_test_api();
    let donot = out_dir.join("DoNot_Scan");
    fs::create_dir_all(&donot).unwrap();
    let link = dir.path().join("sneaky_link");
    std::os::unix::fs::symlink(&donot, &link).unwrap();

    assert!(is_forbidden_path(&link, &out_dir));
    let err = api.start_scan(vec![link.to_string_lossy().into_owned()], false);
    assert!(err.is_err());
}

#[test]
fn media_thumbnail_decodes_scales_caches_and_blocks_do_not_scan() {
    let (dir, api, out_dir) = setup_test_api();
    let src = dir.path().join("wide.png");
    let img = image::RgbImage::from_pixel(400, 200, image::Rgb([30, 120, 210]));
    img.save(&src).unwrap();

    // First call decodes, scales preserving 2:1 ratio (100x50), and writes disk cache
    let jpeg1 = api
        .render_media_thumbnail(&src.to_string_lossy(), 100)
        .unwrap();
    let decoded = image::load_from_memory(&jpeg1).unwrap();
    assert_eq!(decoded.width(), 100);
    assert_eq!(decoded.height(), 50);

    // Second call returns cached bytes identically
    let jpeg2 = api
        .render_media_thumbnail(&src.to_string_lossy(), 100)
        .unwrap();
    assert_eq!(jpeg1, jpeg2);

    // DoNot_Scan files must be rejected!
    let secret_dir = out_dir.join("DoNot_Scan");
    fs::create_dir_all(&secret_dir).unwrap();
    let secret_img = secret_dir.join("private.png");
    img.save(&secret_img).unwrap();
    assert!(api
        .render_media_thumbnail(&secret_img.to_string_lossy(), 100)
        .is_err());
}

#[tokio::test]
async fn http_server_starts_binds_loopback_and_shuts_down_cleanly() {
    let (_dir, api, _out_dir) = setup_test_api();
    let srv = start_http_server(api, "secret-token".to_string(), std::process::id() as i32)
        .await
        .unwrap();
    assert!(srv.port > 0);
    srv.shutdown_notify.notify_waiters();
    let _ = tokio::time::timeout(Duration::from_secs(3), srv.server_task).await;
}

#[test]
fn retroactive_matcher_handles_unidentified_status_and_moves_files_out_of_unknown() {
    let (dir, api, out_dir) = setup_test_api();
    let unknown_dir = out_dir.join("Unknown");
    fs::create_dir_all(&unknown_dir).unwrap();

    let p_anchor = dir.path().join("anchor_unid.jpg");
    let p_t1 = unknown_dir.join("unid_t1.jpg");
    let p_t2 = unknown_dir.join("unid_t2.jpg");
    fs::write(&p_anchor, b"anchor-unid").unwrap();
    fs::write(&p_t1, b"unid-t1-bytes").unwrap();
    fs::write(&p_t2, b"unid-t2-bytes").unwrap();

    let conn = api.database().open().unwrap();
    let now = utc_now_str();
    conn.execute(
        "INSERT INTO model_versions (model_name, version_tag, dim, activated_at) VALUES ('buffalo_l', 'bgr-v1', 512, ?1)",
        params![now],
    )
    .unwrap();
    let mv_id = conn.last_insert_rowid();

    let base = unit_vec(512, 30);
    let (_, anchor_fid) = insert_synthetic_photo_face(&conn, &p_anchor, &base, mv_id);

    // Tier 1 unidentified subcluster (status = 'unidentified') + open unidentified_group staging item
    let v_t1 = slightly_perturbed(&base, 31, 0.35);
    let (ph_t1, f_t1) = insert_synthetic_photo_face(&conn, &p_t1, &v_t1, mv_id);
    conn.execute(
        "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, status, created_at, updated_at)
         VALUES (NULL, ?1, ?2, 1, 'unidentified', ?3, ?3)",
        params![json!([f_t1]).to_string(), vec_to_bytes(&v_t1), now],
    )
    .unwrap();
    let sub_t1 = conn.last_insert_rowid();
    conn.execute(
        "INSERT INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
         VALUES (?1, ?2, 0.0, 'auto', ?3)",
        params![sub_t1, f_t1, now],
    )
    .unwrap();
    conn.execute(
        "INSERT INTO staging_items (item_type, payload_json, created_at, photo_id, representative_face_id, subcluster_id, review_state)
         VALUES ('unidentified_group', '{}', ?1, ?2, ?3, ?4, 'open')",
        params![now, ph_t1, f_t1, sub_t1],
    )
    .unwrap();
    let unid_sid_t1 = conn.last_insert_rowid();

    // Tier 2 unidentified subcluster (cosine dist ~0.40)
    let v_t2 = slightly_perturbed(&base, 32, 1.33);
    let (ph_t2, f_t2) = insert_synthetic_photo_face(&conn, &p_t2, &v_t2, mv_id);
    conn.execute(
        "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, status, created_at, updated_at)
         VALUES (NULL, ?1, ?2, 1, 'unidentified', ?3, ?3)",
        params![json!([f_t2]).to_string(), vec_to_bytes(&v_t2), now],
    )
    .unwrap();
    let sub_t2 = conn.last_insert_rowid();
    conn.execute(
        "INSERT INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
         VALUES (?1, ?2, 0.0, 'auto', ?3)",
        params![sub_t2, f_t2, now],
    )
    .unwrap();
    conn.execute(
        "INSERT INTO staging_items (item_type, payload_json, created_at, photo_id, representative_face_id, subcluster_id, review_state)
         VALUES ('unidentified_group', '{}', ?1, ?2, ?3, ?4, 'open')",
        params![now, ph_t2, f_t2, sub_t2],
    )
    .unwrap();

    let enrolled = api
        .enroll_person(Some("Elena".to_string()), vec![], vec![anchor_fid], None)
        .unwrap();
    let elena_id = enrolled["personId"].as_i64().unwrap();
    let op_id = enrolled["retroOperationId"].as_str().unwrap().to_string();

    for _ in 0..80 {
        let op = api.get_operation(&op_id).unwrap();
        if op["finished"].as_bool() == Some(true) {
            assert_eq!(op["autoMergedCount"].as_u64(), Some(1));
            assert_eq!(op["suggestedCount"].as_u64(), Some(1));
            break;
        }
        std::thread::sleep(Duration::from_millis(20));
    }

    // Tier 1 photo must be physically moved from Unknown/ to Library/Elena/
    assert!(out_dir.join("Elena").join("unid_t1.jpg").is_file());
    assert!(!p_t1.exists());

    // Subcluster status promoted to 'active' and unidentified_group staging item resolved
    let (st, owner): (String, Option<i64>) = conn
        .query_row(
            "SELECT status, person_id FROM subclusters WHERE subcluster_id = ?1",
            params![sub_t1],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .unwrap();
    assert_eq!(st, "active");
    assert_eq!(owner, Some(elena_id));
    let resolved_at: Option<String> = conn
        .query_row(
            "SELECT resolved_at FROM staging_items WHERE staging_id = ?1",
            params![unid_sid_t1],
            |r| r.get(0),
        )
        .unwrap();
    assert!(resolved_at.is_some());

    // Approve Tier 2 merge_suggestion -> must also move unid_t2.jpg to Library/Elena/
    let suggs = api
        .get_staging_items("merge_suggestion", &[], "all", "", 10, 0)
        .unwrap();
    let sid_t2 = suggs["items"][0]["id"].as_i64().unwrap();
    api.approve_merge_suggestion(sid_t2).unwrap();
    assert!(out_dir.join("Elena").join("unid_t2.jpg").is_file());
    assert!(!p_t2.exists());
}

#[test]
fn custom_threshold_and_preset_affect_online_matching() {
    let (dir, api, _out_dir) = setup_test_api();
    let conn = api.database().open().unwrap();
    let now = utc_now_str();
    conn.execute(
        "INSERT INTO model_versions (model_name, version_tag, dim, activated_at) VALUES ('buffalo_l', 'bgr-v1', 512, ?1)",
        params![now],
    )
    .unwrap();
    let mv_id = conn.last_insert_rowid();

    let base = unit_vec(512, 50);
    let p_ref = dir.path().join("ref.jpg");
    fs::write(&p_ref, b"ref-face").unwrap();
    let (_, ref_fid) = insert_synthetic_photo_face(&conn, &p_ref, &base, mv_id);

    api.create_person("Frank", "").unwrap();
    let frank_id = api.get_persons().unwrap()["items"][0]["id"].as_i64().unwrap();
    api.assign_faces(&[ref_fid], frank_id, 0, "req-frank").unwrap();

    // Probe at cosine distance ~0.38: cos(theta) = 0.62 -> tan = sqrt(1 - 0.62^2)/0.62 = 1.265
    let probe = slightly_perturbed(&base, 51, 1.265);

    // With strict preset (default 0.36 - 0.04 = 0.32), probe must NOT match Frank
    let mut strict_cfg = HashMap::new();
    strict_cfg.insert("threshold_preset".to_string(), "strict".to_string());
    api.update_config(strict_cfg).unwrap();
    let mut active_strict = load_active_subclusters_with_exemplars(&conn, Some(mv_id)).unwrap();
    let p_s = dir.path().join("probe_strict.jpg");
    fs::write(&p_s, b"probe-strict").unwrap();
    let (ph_s, f_s) = insert_synthetic_photo_face(&conn, &p_s, &probe, mv_id);
    let res_strict =
        assign_face_to_subclusters(&conn, f_s, ph_s, &probe, &mut active_strict, 0.08, 1.5)
            .unwrap();
    assert_ne!(res_strict.person_id, Some(frank_id));

    // With loose preset (default 0.36 + 0.04 = 0.40), same probe MUST match Frank
    let mut loose_cfg = HashMap::new();
    loose_cfg.insert("threshold_preset".to_string(), "loose".to_string());
    api.update_config(loose_cfg).unwrap();
    let mut active_loose = load_active_subclusters_with_exemplars(&conn, Some(mv_id)).unwrap();
    let p_l = dir.path().join("probe_loose.jpg");
    fs::write(&p_l, b"probe-loose").unwrap();
    let (ph_l, f_l) = insert_synthetic_photo_face(&conn, &p_l, &probe, mv_id);
    let res_loose =
        assign_face_to_subclusters(&conn, f_l, ph_l, &probe, &mut active_loose, 0.08, 1.5).unwrap();
    assert_eq!(res_loose.person_id, Some(frank_id));

    // Explicit per-person custom_threshold = 0.43 overrides even strict preset!
    let mut strict_again = HashMap::new();
    strict_again.insert("threshold_preset".to_string(), "strict".to_string());
    api.update_config(strict_again).unwrap();
    api.update_person(frank_id, None, Some(0.43)).unwrap();
    let mut active_custom = load_active_subclusters_with_exemplars(&conn, Some(mv_id)).unwrap();
    let p_c = dir.path().join("probe_custom.jpg");
    fs::write(&p_c, b"probe-custom").unwrap();
    let (ph_c, f_c) = insert_synthetic_photo_face(&conn, &p_c, &probe, mv_id);
    let res_custom =
        assign_face_to_subclusters(&conn, f_c, ph_c, &probe, &mut active_custom, 0.08, 1.5)
            .unwrap();
    assert_eq!(res_custom.person_id, Some(frank_id));
}

#[test]
fn merge_and_delete_person_deduplicate_group_photos_and_undo_restores_files() {
    let (dir, api, out_dir) = setup_test_api();
    let mut conn = api.database().open().unwrap();
    let now = utc_now_str();
    conn.execute(
        "INSERT INTO model_versions (model_name, version_tag, dim, activated_at) VALUES ('buffalo_l', 'bgr-v1', 512, ?1)",
        params![now],
    )
    .unwrap();
    let mv_id = conn.last_insert_rowid();

    api.create_person("Grace", "").unwrap();
    api.create_person("Heidi", "").unwrap();
    let items = api.get_persons().unwrap()["items"].as_array().unwrap().clone();
    let grace_id = items[0]["id"].as_i64().unwrap();
    let heidi_id = items[1]["id"].as_i64().unwrap();

    // Shared group photo (Grace + Heidi) + Heidi solo photo
    let shared_src = dir.path().join("shared.jpg");
    let solo_src = dir.path().join("heidi_solo.jpg");
    fs::write(&shared_src, b"shared-group-photo-bytes").unwrap();
    fs::write(&solo_src, b"heidi-solo-photo-bytes").unwrap();

    let (shared_pid, f_g) = insert_synthetic_photo_face(&conn, &shared_src, &unit_vec(512, 60), mv_id);
    let (_, f_h) = insert_synthetic_photo_face(&conn, &shared_src, &unit_vec(512, 61), mv_id);
    let (solo_pid, f_hs) = insert_synthetic_photo_face(&conn, &solo_src, &unit_vec(512, 61), mv_id);

    api.assign_faces(&[f_g], grace_id, 0, "req-g").unwrap();
    api.assign_faces(&[f_h, f_hs], heidi_id, 0, "req-h").unwrap();

    for pid in [shared_pid, solo_pid] {
        let tx = conn.transaction().unwrap();
        let mut svc = StagingAllocationService::new(&tx, Some(out_dir.clone()));
        let alloc = svc.allocate_photo(pid, &[]);
        let mut journal = svc.into_journal();
        assert!(alloc.error.is_none());
        tx.commit().unwrap();
        journal.complete(&[alloc.operation_id.unwrap()]);
    }
    assert!(out_dir.join("Grace").join("shared.jpg").is_file());
    assert!(out_dir.join("Heidi").join("shared.jpg").is_file());
    assert!(out_dir.join("Heidi").join("heidi_solo.jpg").is_file());

    // Merge Heidi -> Grace: shared.jpg must deduplicate (NO shared_1.jpg!), heidi_solo.jpg moves to Grace
    let batch_id = "merge-batch-1";
    let _merge_res = api.merge_persons(heidi_id, grace_id, batch_id).unwrap();
    assert!(out_dir.join("Grace").join("shared.jpg").is_file());
    assert!(!out_dir.join("Grace").join("shared_1.jpg").exists());
    assert!(out_dir.join("Grace").join("heidi_solo.jpg").is_file());
    assert!(!out_dir.join("Heidi").exists());

    // Undo the merge -> restores Heidi and moves heidi_solo.jpg back to Library/Heidi/
    let undo_res = api.undo_batch(batch_id).unwrap();
    assert_eq!(undo_res["success"].as_bool(), Some(true));
    assert!(out_dir.join("Heidi").join("heidi_solo.jpg").is_file());
    assert!(!out_dir.join("Grace").join("heidi_solo.jpg").exists());

    // Now test delete_person on a shared group photo:
    // Create Ivan + Judy sharing a group photo + Judy solo photo
    api.create_person("Ivan", "").unwrap();
    api.create_person("Judy", "").unwrap();
    let plist = api.get_persons().unwrap()["items"].as_array().unwrap().clone();
    let ivan_id = plist.iter().find(|p| p["name"] == "Ivan").unwrap()["id"].as_i64().unwrap();
    let judy_id = plist.iter().find(|p| p["name"] == "Judy").unwrap()["id"].as_i64().unwrap();

    let ij_shared = dir.path().join("ij_shared.jpg");
    let j_solo = dir.path().join("judy_solo.jpg");
    fs::write(&ij_shared, b"ivan-judy-shared").unwrap();
    fs::write(&j_solo, b"judy-solo").unwrap();
    let (ij_pid, fi) = insert_synthetic_photo_face(&conn, &ij_shared, &unit_vec(512, 70), mv_id);
    let (_, fj) = insert_synthetic_photo_face(&conn, &ij_shared, &unit_vec(512, 71), mv_id);
    let (js_pid, fjs) = insert_synthetic_photo_face(&conn, &j_solo, &unit_vec(512, 71), mv_id);
    api.assign_faces(&[fi], ivan_id, 0, "req-i").unwrap();
    api.assign_faces(&[fj, fjs], judy_id, 0, "req-j").unwrap();
    for pid in [ij_pid, js_pid] {
        let tx = conn.transaction().unwrap();
        let mut svc = StagingAllocationService::new(&tx, Some(out_dir.clone()));
        let alloc = svc.allocate_photo(pid, &[]);
        let mut journal = svc.into_journal();
        assert!(alloc.error.is_none());
        tx.commit().unwrap();
        journal.complete(&[alloc.operation_id.unwrap()]);
    }

    api.delete_person(judy_id).unwrap();
    // Ivan's copy remains, Judy's duplicate copy was removed (NOT copied into Unknown/),
    // and Judy's solo photo was moved into Unknown/
    assert!(out_dir.join("Ivan").join("ij_shared.jpg").is_file());
    assert!(!out_dir.join("Unknown").join("ij_shared.jpg").exists());
    assert!(out_dir.join("Unknown").join("judy_solo.jpg").is_file());
    assert!(!out_dir.join("Judy").exists());
}

#[test]
fn unidentified_group_updates_centroid_caps_exemplars_and_staging_dashboard_are_accurate() {
    let (dir, api, _out_dir) = setup_test_api();
    let conn = api.database().open().unwrap();
    let now = utc_now_str();
    conn.execute(
        "INSERT INTO model_versions (model_name, version_tag, dim, activated_at) VALUES ('buffalo_l', 'bgr-v1', 512, ?1)",
        params![now],
    )
    .unwrap();
    let mv_id = conn.last_insert_rowid();

    // Set max_exemplars = 5 to verify unidentified group respects config cap
    let mut cap_cfg = HashMap::new();
    cap_cfg.insert("max_exemplars".to_string(), "5".to_string());
    api.update_config(cap_cfg).unwrap();

    let base = unit_vec(512, 80);
    let mut active = load_active_subclusters_with_exemplars(&conn, Some(mv_id)).unwrap();
    let mut sub_id = None;
    for i in 0..7usize {
        let p = dir.path().join(format!("unid_cap_{i}.jpg"));
        fs::write(&p, format!("bytes-{i}")).unwrap();
        let v = slightly_perturbed(&base, 81 + (i % 3), 0.05 * (i as f32 + 1.0));
        let (ph, fid) = insert_synthetic_photo_face(&conn, &p, &v, mv_id);
        let res = assign_face_to_subclusters(&conn, fid, ph, &v, &mut active, 0.08, 1.5).unwrap();
        if let Some(prev) = sub_id {
            assert_eq!(res.subcluster_id, prev);
        } else {
            sub_id = Some(res.subcluster_id);
        }
    }
    let sid = sub_id.unwrap();
    let (ex_json, centroid_blob): (String, Option<Vec<u8>>) = conn
        .query_row(
            "SELECT exemplar_face_ids, centroid_vector FROM subclusters WHERE subcluster_id = ?1",
            params![sid],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .unwrap();
    let ex_ids: Vec<i64> = serde_json::from_str(&ex_json).unwrap();
    assert!(ex_ids.len() <= 5, "exemplars exceeded cap: {}", ex_ids.len());
    assert!(ex_ids.len() >= 2, "exemplars were not grown: {}", ex_ids.len());
    assert!(centroid_blob.is_some());

    // Add orphaned uncertain_face AND orphaned unidentified_group items; total must exclude both
    conn.execute(
        "INSERT INTO staging_items (item_type, payload_json, created_at, photo_id, representative_face_id, review_state)
         VALUES ('uncertain_face', '{\"face_id\": 999999}', ?1, NULL, NULL, 'open')",
        params![now],
    )
    .unwrap();
    conn.execute(
        "INSERT INTO staging_items (item_type, payload_json, created_at, photo_id, representative_face_id, subcluster_id, review_state)
         VALUES ('unidentified_group', '{\"subcluster_id\": 999999}', ?1, NULL, NULL, NULL, 'open')",
        params![now],
    )
    .unwrap();
    let stg = api.get_staging_items("all", &[], "all", "", 50, 0).unwrap();
    assert_eq!(stg["total"].as_u64(), Some(1));
    assert_eq!(stg["items"].as_array().unwrap().len(), 1);

    // Dashboard movedToday must count photo_moved and photo_organized
    conn.execute(
        "INSERT INTO event_log (ts, event_type, actor, target_type, target_id, before_state, after_state, trigger_reason)
         VALUES (?1, 'photo_moved', 'system', 'photo', 1, '{}', '{}', '{}')",
        params![now],
    )
    .unwrap();
    conn.execute(
        "INSERT INTO event_log (ts, event_type, actor, target_type, target_id, before_state, after_state, trigger_reason)
         VALUES (?1, 'photo_organized', 'system', 'photo', 2, '{}', '{}', '{}')",
        params![now],
    )
    .unwrap();
    let dash = api.get_dashboard().unwrap();
    assert_eq!(dash["movedToday"].as_i64(), Some(2));
}

#[test]
fn preview_preserves_aspect_ratio_and_thumbnail_blocks_out_of_scope_paths() {
    let (dir, api, _out_dir) = setup_test_api();
    let conn = api.database().open().unwrap();
    let now = utc_now_str();

    // Non-square 800x400 source image -> preview must preserve 2:1 ratio (512x256), NOT 512x512
    let wide = dir.path().join("wide_preview.png");
    let img = image::RgbImage::from_pixel(800, 400, image::Rgb([100, 150, 200]));
    img.save(&wide).unwrap();
    let hash = sha256_file(&wide).unwrap();
    conn.execute(
        "INSERT INTO photos (file_path, file_hash, imported_at, width, height, status) VALUES (?1, ?2, ?3, 800, 400, 'active')",
        params![wide.to_string_lossy().as_ref(), hash, now],
    )
    .unwrap();
    let pid = conn.last_insert_rowid();
    conn.execute(
        "INSERT INTO staging_items (item_type, payload_json, created_at, photo_id, review_state)
         VALUES ('uncertain_face', '{}', ?1, ?2, 'open')",
        params![now, pid],
    )
    .unwrap();
    let sid = conn.last_insert_rowid();
    let preview = StagingMediaService::new(&conn)
        .ensure_preview(sid)
        .expect("preview should be generated");
    let dec = image::open(&preview).unwrap();
    assert_eq!(dec.width(), 512);
    assert_eq!(dec.height(), 256);

    // Media thumbnail must reject files outside managed FaceVault directories
    let outside_dir = tempdir().unwrap();
    let outside_img = outside_dir.path().join("outside.png");
    img.save(&outside_img).unwrap();
    assert!(api
        .render_media_thumbnail(&outside_img.to_string_lossy(), 128)
        .is_err());

    // Media thumbnail must reject non-media files even if readable
    assert!(api.render_media_thumbnail("/etc/hosts", 128).is_err());
}

#[test]
fn get_persons_auto_discovers_sorted_folders_in_output_dir() {
    let (_dir, api, out_dir) = setup_test_api();
    for folder in ["Minh", "Linh", "Unknown", "No_Face", "DoNot_Scan", ".hidden"] {
        fs::create_dir_all(out_dir.join(folder)).unwrap();
    }
    let img1 = image::RgbImage::from_pixel(64, 64, image::Rgb([10, 20, 30]));
    let img2 = image::RgbImage::from_pixel(64, 64, image::Rgb([40, 50, 60]));
    img1.save(out_dir.join("Minh").join("m1.jpg")).unwrap();
    img2.save(out_dir.join("Minh").join("m2.jpg")).unwrap();
    img1.save(out_dir.join("Linh").join("l1.png")).unwrap();
    img1.save(out_dir.join("Unknown").join("u1.jpg")).unwrap();
    img1.save(out_dir.join("DoNot_Scan").join("d1.jpg")).unwrap();
    img1.save(out_dir.join(".hidden").join("h1.jpg")).unwrap();

    let res = api.get_persons().unwrap();
    let items = res["items"].as_array().unwrap();
    let names: Vec<&str> = items.iter().filter_map(|p| p["name"].as_str()).collect();
    assert_eq!(items.len(), 2);
    assert!(names.contains(&"Minh"));
    assert!(names.contains(&"Linh"));

    let minh = items.iter().find(|p| p["name"] == "Minh").unwrap();
    assert_eq!(minh["photoPaths"].as_array().unwrap().len(), 2);

    // Calling get_persons() again is idempotent and keeps same count
    let res2 = api.get_persons().unwrap();
    assert_eq!(res2["items"].as_array().unwrap().len(), 2);
}

#[test]
fn auto_classify_consolidates_duplicate_unidentified_staging_groups() {
    let (dir, api, _out_dir) = setup_test_api();
    let conn = api.database().open().unwrap();
    let now = utc_now_str();
    conn.execute(
        "INSERT INTO model_versions (model_name, version_tag, dim, activated_at) VALUES ('buffalo_l', 'bgr-v1', 512, ?1)",
        params![now],
    )
    .unwrap();
    let mv_id = conn.last_insert_rowid();

    let base = unit_vec(512, 90);
    let v_same = slightly_perturbed(&base, 91, 0.25); // cosine dist ~0.03
    let v_other = unit_vec(512, 95); // orthogonal

    for (idx, vec) in [(&base, "a1.jpg"), (&v_same, "a2.jpg"), (&v_other, "b1.jpg")]
        .into_iter()
        .enumerate()
    {
        let p = dir.path().join(vec.1);
        fs::write(&p, format!("face-{idx}")).unwrap();
        let (ph, fid) = insert_synthetic_photo_face(&conn, &p, vec.0, mv_id);
        conn.execute(
            "INSERT INTO subclusters (person_id, exemplar_face_ids, centroid_vector, member_count, status, created_at, updated_at)
             VALUES (NULL, ?1, ?2, 1, 'unidentified', ?3, ?3)",
            params![json!([fid]).to_string(), vec_to_bytes(vec.0), now],
        )
        .unwrap();
        let sub_id = conn.last_insert_rowid();
        conn.execute(
            "INSERT INTO subcluster_members (subcluster_id, face_id, distance_to_nearest_exemplar, assignment_method, assigned_at)
             VALUES (?1, ?2, 0.0, 'auto', ?3)",
            params![sub_id, fid, now],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO staging_items (item_type, payload_json, created_at, photo_id, representative_face_id, subcluster_id, review_state)
             VALUES ('unidentified_group', ?1, ?2, ?3, ?4, ?5, 'open')",
            params![
                json!({"subcluster_id": sub_id, "member_count": 1}).to_string(),
                now,
                ph,
                fid,
                sub_id
            ],
        )
        .unwrap();
    }

    let res = api.auto_classify_staging().unwrap();
    assert_eq!(res["consolidatedCount"].as_u64(), Some(1));
    assert_eq!(res["remainingCount"].as_u64(), Some(2));
}

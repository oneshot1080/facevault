use std::collections::{HashMap, HashSet};
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use axum::body::Body;
use axum::extract::State;
use axum::http::{header, Method, Request, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::any;
use axum::{Json, Router};
use serde_json::{json, Map, Value};
use subtle::ConstantTimeEq;
use tokio::net::TcpListener;
use tokio::sync::Notify;

use crate::api::BackendApi;
use crate::db::utc_now_iso;
use crate::error::{ApiError, ApiResult};
use crate::lock::pid_exists;

const MAX_BODY_BYTES: usize = 1_048_576;
const MAX_URI_LEN: usize = 65_536;

#[derive(Clone)]
pub struct AppState {
    pub api: Arc<BackendApi>,
    pub launch_token: String,
    pub shutdown_notify: Arc<Notify>,
}

pub struct RunningHttpServer {
    pub port: u16,
    pub shutdown_notify: Arc<Notify>,
    pub server_task: tokio::task::JoinHandle<()>,
}

pub async fn start_http_server(
    api: Arc<BackendApi>,
    launch_token: String,
    parent_pid: i32,
) -> ApiResult<RunningHttpServer> {
    if launch_token.is_empty() {
        return Err(ApiError::Validation(
            "launch_token must be nonempty".to_string(),
        ));
    }
    let listener = TcpListener::bind(SocketAddr::from(([127, 0, 0, 1], 0)))
        .await
        .map_err(|e| ApiError::internal_msg(format!("bind 127.0.0.1:0 failed: {e}")))?;
    let port = listener
        .local_addr()
        .map_err(|e| ApiError::internal_msg(e.to_string()))?
        .port();

    let shutdown_notify = Arc::new(Notify::new());
    let state = AppState {
        api: api.clone(),
        launch_token,
        shutdown_notify: shutdown_notify.clone(),
    };

    let app = Router::new()
        .route("/", any(dispatch_request))
        .route("/{*path}", any(dispatch_request))
        .with_state(state);

    // Watch parent PID on background task
    if parent_pid > 0 {
        let notify_watch = shutdown_notify.clone();
        let api_watch = api.clone();
        tokio::spawn(async move {
            let mut interval = tokio::time::interval(Duration::from_millis(100));
            loop {
                interval.tick().await;
                if !pid_exists(parent_pid as u32) {
                    crate::logging::log_info("Desktop parent process exited; stopping HTTP server");
                    let api_clone = api_watch.clone();
                    let _ = tokio::task::spawn_blocking(move || {
                        api_clone.shutdown(Duration::from_secs(2));
                    })
                    .await;
                    notify_watch.notify_waiters();
                    break;
                }
            }
        });
    }

    let notify_srv = shutdown_notify.clone();
    let server_task = tokio::spawn(async move {
        let server = axum::serve(listener, app).with_graceful_shutdown(async move {
            notify_srv.notified().await;
        });
        if let Err(err) = server.await {
            crate::logging::log_error(&format!("HTTP server exited with error: {err}"));
        }
    });

    Ok(RunningHttpServer {
        port,
        shutdown_notify,
        server_task,
    })
}

async fn dispatch_request(State(state): State<AppState>, req: Request<Body>) -> Response {
    let uri_str = req.uri().to_string();
    if uri_str.len() > MAX_URI_LEN {
        return ApiError::UriTooLong.into_response();
    }

    // Constant-time token auth check before routing or method dispatch
    let supplied = req
        .headers()
        .get("X-FaceVault-Token")
        .map(|v| v.as_bytes())
        .unwrap_or(&[]);
    let expected = state.launch_token.as_bytes();
    let authed = supplied.len() == expected.len() && bool::from(supplied.ct_eq(expected));
    if !authed {
        return ApiError::Unauthorized.into_response();
    }

    let method = req.method().clone();
    let path = req.uri().path().to_string();
    let raw_query = req.uri().query().unwrap_or("").to_string();

    let quiet = path == "/health" || path == "/media/thumbnail";
    if !quiet {
        crate::logging::log_info(&format!("HTTP request starting: {method} {path}"));
    }
    let response = if method == Method::GET && path == "/media/thumbnail" {
        match handle_media_thumbnail(state, &raw_query).await {
            Ok(bytes) => (
                StatusCode::OK,
                [
                    (header::CONTENT_TYPE, "image/jpeg"),
                    (header::CACHE_CONTROL, "private, max-age=3600"),
                ],
                bytes,
            )
                .into_response(),
            Err(err) => err.into_response(),
        }
    } else {
        match handle_authenticated(state, method.clone(), path.clone(), raw_query, req).await {
            Ok((status, payload)) => (status, Json(payload)).into_response(),
            Err(err) => err.into_response(),
        }
    };
    if !quiet {
        crate::logging::log_info(&format!("HTTP request finished: {method} {path}"));
    }
    response
}

async fn handle_media_thumbnail(state: AppState, raw_query: &str) -> ApiResult<Vec<u8>> {
    let query = parse_query(raw_query);
    validate_query(&query, &["path", "maxDim"])?;
    let media_path = query_value(&query, "path", "")?;
    if media_path.trim().is_empty() {
        return Err(ApiError::Validation("path must not be empty".to_string()));
    }
    let max_dim = query_int(&query, "maxDim", 512, true)? as u32;
    let api = state.api.clone();
    tokio::task::spawn_blocking(move || api.render_media_thumbnail(&media_path, max_dim))
        .await
        .map_err(|e| ApiError::internal_msg(format!("blocking task panic: {e}")))?
}

async fn handle_authenticated(
    state: AppState,
    method: Method,
    path: String,
    raw_query: String,
    req: Request<Body>,
) -> ApiResult<(StatusCode, Value)> {
    let query = parse_query(&raw_query);

    match method {
        Method::GET => handle_get(state, &path, &query).await,
        Method::POST => handle_post(state, &path, &query, req).await,
        Method::PATCH => handle_patch(state, &path, &query, req).await,
        Method::DELETE => handle_delete(state, &path, &query).await,
        _ => Err(ApiError::NotFound("Not found".to_string())),
    }
}

async fn run_blocking<F>(f: F) -> ApiResult<Value>
where
    F: FnOnce() -> ApiResult<Value> + Send + 'static,
{
    tokio::task::spawn_blocking(f)
        .await
        .map_err(|e| ApiError::internal_msg(format!("blocking task panic: {e}")))?
}

async fn handle_get(
    state: AppState,
    path: &str,
    query: &HashMap<String, Vec<String>>,
) -> ApiResult<(StatusCode, Value)> {
    let api = state.api.clone();
    match path {
        "/health" => {
            validate_query(query, &[])?;
            Ok((
                StatusCode::OK,
                json!({ "status": "ok", "timestamp": utc_now_iso() }),
            ))
        }
        "/dashboard" => {
            validate_query(query, &[])?;
            Ok((StatusCode::OK, run_blocking(move || api.get_dashboard()).await?))
        }
        "/config" => {
            validate_query(query, &[])?;
            Ok((StatusCode::OK, run_blocking(move || api.get_config()).await?))
        }
        "/folders" => {
            validate_query(query, &[])?;
            Ok((StatusCode::OK, run_blocking(move || api.get_folders()).await?))
        }
        "/persons" => {
            validate_query(query, &[])?;
            Ok((StatusCode::OK, run_blocking(move || api.get_persons()).await?))
        }
        "/staging" => {
            validate_query(
                query,
                &["filterType", "tag", "tagMode", "sourceState", "limit", "offset"],
            )?;
            let tag_mode = query_value(query, "tagMode", "all")?.to_ascii_lowercase();
            if tag_mode != "all" && tag_mode != "any" {
                return Err(ApiError::Validation(
                    "tagMode must be all or any".to_string(),
                ));
            }
            let filter_type = query_value(query, "filterType", "all")?;
            let tags = query.get("tag").cloned().unwrap_or_default();
            let source_state = query_value(query, "sourceState", "")?;
            let limit = query_int(query, "limit", 50, true)? as usize;
            let offset = query_int(query, "offset", 0, false)? as usize;
            Ok((
                StatusCode::OK,
                run_blocking(move || {
                    api.get_staging_items(&filter_type, &tags, &tag_mode, &source_state, limit, offset)
                })
                .await?,
            ))
        }
        "/events" => {
            validate_query(query, &["filterActor", "limit", "offset"])?;
            let actor = query_value(query, "filterActor", "all")?;
            if !matches!(actor.as_str(), "all" | "system" | "user") {
                return Err(ApiError::Validation(
                    "filterActor must be all, system, or user".to_string(),
                ));
            }
            let limit = query_int(query, "limit", 50, true)? as usize;
            let offset = query_int(query, "offset", 0, false)? as usize;
            Ok((
                StatusCode::OK,
                run_blocking(move || api.get_events(&actor, limit, offset)).await?,
            ))
        }
        _ => {
            let parts = split_path(path);
            if parts.len() == 2 && parts[0] == "operations" {
                validate_query(query, &[])?;
                let op_id = parts[1].to_string();
                return Ok((
                    StatusCode::OK,
                    run_blocking(move || api.get_operation(&op_id)).await?,
                ));
            }
            Err(ApiError::NotFound("Not found".to_string()))
        }
    }
}

async fn handle_post(
    state: AppState,
    path: &str,
    query: &HashMap<String, Vec<String>>,
    req: Request<Body>,
) -> ApiResult<(StatusCode, Value)> {
    validate_query(query, &[])?;
    let api = state.api.clone();
    let parts = split_path(path);

    // Body-less POST endpoints (same behavior as Python http_server.py)
    if path == "/backend/shutdown" {
        let notify = state.shutdown_notify.clone();
        let api_shut = api.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(20)).await;
            let _ = tokio::task::spawn_blocking(move || {
                api_shut.shutdown(Duration::from_secs(2));
            })
            .await;
            notify.notify_waiters();
        });
        return Ok((
            StatusCode::OK,
            json!({ "success": true, "message": "Shutdown scheduled" }),
        ));
    }
    if path == "/operations/gpu-benchmark" {
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.run_gpu_benchmark()).await?,
        ));
    }
    if path == "/staging/auto-classify" {
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.auto_classify_staging()).await?,
        ));
    }
    if path == "/staging/approve-all" {
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.approve_all_merge_suggestions()).await?,
        ));
    }
    if path == "/persons/sync-library" {
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.sync_library_embeddings(16)).await?,
        ));
    }
    if parts.len() == 3 && parts[0] == "staging" && parts[2] == "approve" {
        let id = parse_route_id(parts[1], "staging id")?;
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.approve_merge_suggestion(id)).await?,
        ));
    }
    if parts.len() == 3 && parts[0] == "staging" && parts[2] == "dismiss" {
        let id = parse_route_id(parts[1], "staging id")?;
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.dismiss_merge_suggestion(id)).await?,
        ));
    }
    if parts.len() == 3 && parts[0] == "events" && parts[2] == "undo" {
        let id = parse_route_id(parts[1], "event id")?;
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.undo(id)).await?,
        ));
    }
    if parts.len() == 3 && parts[0] == "operations" && parts[2] == "cancel" {
        let op_id = parts[1].to_string();
        if op_id.is_empty() {
            return Err(ApiError::NotFound("Operation not found".to_string()));
        }
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.cancel_operation(&op_id)).await?,
        ));
    }

    // JSON-body POST endpoints
    let body = read_json_object(req).await?;

    if path == "/operations/scan" {
        check_fields(&body, &["paths"], &["forceReprocess"])?;
        let paths = get_string_list(&body, "paths")?;
        let force = if body.contains_key("forceReprocess") {
            get_bool(&body, "forceReprocess")?
        } else {
            false
        };
        return Ok((
            StatusCode::ACCEPTED,
            run_blocking(move || api.start_scan(paths, force)).await?,
        ));
    }
    if path == "/operations/refinement" {
        check_fields(&body, &[], &["maxCandidates", "requestId", "sinceUnix"])?;
        let max_c = if body.contains_key("maxCandidates") {
            Some(get_int(&body, "maxCandidates", true)? as usize)
        } else {
            None
        };
        let req_id = if body.contains_key("requestId") {
            Some(get_string(&body, "requestId", false)?)
        } else {
            None
        };
        let since = if body.contains_key("sinceUnix") {
            let v = get_number(&body, "sinceUnix")?;
            if v < 0.0 {
                return Err(ApiError::Validation(
                    "sinceUnix must be non-negative".to_string(),
                ));
            }
            Some(v)
        } else {
            None
        };
        return Ok((
            StatusCode::ACCEPTED,
            run_blocking(move || api.start_refinement(max_c, req_id, since)).await?,
        ));
    }
    if path == "/persons/enroll" {
        check_fields(&body, &["name"], &["samplePaths", "faceIds"])?;
        let name = get_string(&body, "name", true)?;
        let sample_paths = if body.contains_key("samplePaths") {
            get_string_list(&body, "samplePaths")?
        } else {
            Vec::new()
        };
        let face_ids = if body.contains_key("faceIds") {
            get_int_list(&body, "faceIds", true)?
        } else {
            Vec::new()
        };
        if sample_paths.is_empty() && face_ids.is_empty() {
            return Err(ApiError::Validation(
                "At least one sample path or face ID is required for enrollment".to_string(),
            ));
        }
        return Ok((
            StatusCode::CREATED,
            run_blocking(move || api.enroll_person(Some(name), sample_paths, face_ids, None))
                .await?,
        ));
    }
    if path == "/persons" {
        check_fields(&body, &["name", "samplePath"], &[])?;
        let name = get_string(&body, "name", false)?;
        let sample_path = get_string(&body, "samplePath", false)?;
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.create_person(&name, &sample_path)).await?,
        ));
    }
    if path == "/persons/merge" {
        check_fields(&body, &["sourcePersonId", "targetPersonId", "batchId"], &[])?;
        let src = get_int(&body, "sourcePersonId", true)?;
        let tgt = get_int(&body, "targetPersonId", true)?;
        let batch_id = get_string(&body, "batchId", false)?;
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.merge_persons(src, tgt, &batch_id)).await?,
        ));
    }
    if parts.len() == 3 && parts[0] == "persons" && parts[2] == "samples" {
        check_fields(&body, &["samplePath"], &[])?;
        let pid = parse_route_id(parts[1], "person id")?;
        let sample_path = get_string(&body, "samplePath", false)?;
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.add_sample(pid, &sample_path)).await?,
        ));
    }
    if parts.len() == 3 && parts[0] == "persons" && parts[2] == "enroll" {
        check_fields(&body, &[], &["samplePaths", "faceIds", "name"])?;
        let pid = parse_route_id(parts[1], "person id")?;
        let sample_paths = if body.contains_key("samplePaths") {
            get_string_list(&body, "samplePaths")?
        } else {
            Vec::new()
        };
        let face_ids = if body.contains_key("faceIds") {
            get_int_list(&body, "faceIds", true)?
        } else {
            Vec::new()
        };
        if sample_paths.is_empty() && face_ids.is_empty() {
            return Err(ApiError::Validation(
                "At least one sample path or face ID is required for enrollment".to_string(),
            ));
        }
        let name = if body.contains_key("name") {
            Some(get_string(&body, "name", false)?)
        } else {
            None
        };
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.enroll_person(name, sample_paths, face_ids, Some(pid)))
                .await?,
        ));
    }
    if path == "/staging/resolve" {
        check_fields(&body, &["stagingIds", "resolution"], &[])?;
        let sids = get_int_list(&body, "stagingIds", true)?;
        if sids.is_empty() {
            return Err(ApiError::Validation(
                "stagingIds must not be empty".to_string(),
            ));
        }
        let resolution = get_string(&body, "resolution", true)?;
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.resolve_staging_items(&sids, &resolution)).await?,
        ));
    }
    if parts.len() == 4 && parts[0] == "staging" && parts[2] == "replacement" && parts[3] == "check" {
        check_fields(&body, &["replacementPath"], &[])?;
        let sid = parse_route_id(parts[1], "staging id")?;
        let rp = get_string(&body, "replacementPath", true)?;
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.check_staging_replacement(sid, &rp)).await?,
        ));
    }
    if parts.len() == 3 && parts[0] == "staging" && parts[2] == "replacement" {
        check_fields(&body, &["replacementPath", "confirmed"], &[])?;
        let sid = parse_route_id(parts[1], "staging id")?;
        let rp = get_string(&body, "replacementPath", true)?;
        let confirmed = get_bool(&body, "confirmed")?;
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.attach_staging_replacement(sid, &rp, confirmed)).await?,
        ));
    }
    if path == "/events/undo-batch" {
        check_fields(&body, &["batchId"], &[])?;
        let batch_id = get_string(&body, "batchId", true)?;
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.undo_batch(&batch_id)).await?,
        ));
    }
    if path == "/operations/faces/assign" {
        check_fields(&body, &["faceIds", "personId", "subclusterId", "requestId"], &[])?;
        let face_ids = get_int_list(&body, "faceIds", true)?;
        let pid = get_int(&body, "personId", false)?;
        let sid = get_int(&body, "subclusterId", false)?;
        let req_id = get_string(&body, "requestId", false)?;
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.assign_faces(&face_ids, pid, sid, &req_id)).await?,
        ));
    }
    if path == "/operations/composite/preview" || path == "/operations/composite/apply" {
        check_fields(
            &body,
            &["actionType", "sourcePersonId", "targetPersonId", "targetIds", "requestId"],
            &[],
        )?;
        let action_type = get_string(&body, "actionType", true)?;
        let src = get_int(&body, "sourcePersonId", false)?;
        let tgt = get_int(&body, "targetPersonId", false)?;
        let target_ids = get_int_list(&body, "targetIds", false)?;
        let req_id = get_string(&body, "requestId", false)?;
        let is_preview = path.ends_with("/preview");
        return Ok((
            StatusCode::OK,
            run_blocking(move || {
                if is_preview {
                    api.preview_composite_action(&action_type, src, tgt, &target_ids, &req_id)
                } else {
                    api.apply_composite_action(&action_type, src, tgt, &target_ids, &req_id)
                }
            })
            .await?,
        ));
    }

    Err(ApiError::NotFound("Not found".to_string()))
}

async fn handle_patch(
    state: AppState,
    path: &str,
    query: &HashMap<String, Vec<String>>,
    req: Request<Body>,
) -> ApiResult<(StatusCode, Value)> {
    validate_query(query, &[])?;
    let body = read_json_object(req).await?;
    let api = state.api.clone();

    if path == "/config" {
        check_fields(&body, &["settings"], &[])?;
        let Some(Value::Object(map)) = body.get("settings") else {
            return Err(ApiError::Validation(
                "settings must be an object".to_string(),
            ));
        };
        let mut settings = HashMap::new();
        for (k, v) in map {
            let Some(s) = v.as_str() else {
                return Err(ApiError::Validation(
                    "settings must be an object".to_string(),
                ));
            };
            settings.insert(k.clone(), s.to_string());
        }
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.update_config(settings)).await?,
        ));
    }
    if path == "/folders" {
        check_fields(&body, &["watchedFolders", "excludeFolders"], &[])?;
        let watched = get_string_list(&body, "watchedFolders")?;
        let excluded = get_string_list(&body, "excludeFolders")?;
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.update_folders(watched, excluded)).await?,
        ));
    }
    let parts = split_path(path);
    if parts.len() == 2 && parts[0] == "persons" {
        check_fields(&body, &[], &["name", "customThreshold"])?;
        if body.is_empty() {
            return Err(ApiError::Validation(
                "At least one person field is required".to_string(),
            ));
        }
        let pid = parse_route_id(parts[1], "person id")?;
        let name = if body.contains_key("name") {
            Some(get_string(&body, "name", false)?)
        } else {
            None
        };
        let custom_th = if body.contains_key("customThreshold") {
            Some(get_number(&body, "customThreshold")?)
        } else {
            None
        };
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.update_person(pid, name, custom_th)).await?,
        ));
    }

    Err(ApiError::NotFound("Not found".to_string()))
}

async fn handle_delete(
    state: AppState,
    path: &str,
    query: &HashMap<String, Vec<String>>,
) -> ApiResult<(StatusCode, Value)> {
    validate_query(query, &[])?;
    let parts = split_path(path);
    if parts.len() == 2 && parts[0] == "persons" {
        let pid = parse_route_id(parts[1], "person id")?;
        let api = state.api.clone();
        return Ok((
            StatusCode::OK,
            run_blocking(move || api.delete_person(pid)).await?,
        ));
    }
    Err(ApiError::NotFound("Not found".to_string()))
}

fn split_path(path: &str) -> Vec<&str> {
    path.trim_matches('/')
        .split('/')
        .filter(|s| !s.is_empty())
        .collect()
}

fn parse_query(raw: &str) -> HashMap<String, Vec<String>> {
    let mut out: HashMap<String, Vec<String>> = HashMap::new();
    if raw.is_empty() {
        return out;
    }
    for (k, v) in form_urlencoded::parse(raw.as_bytes()) {
        out.entry(k.into_owned()).or_default().push(v.into_owned());
    }
    out
}

fn validate_query(query: &HashMap<String, Vec<String>>, allowed: &[&str]) -> ApiResult<()> {
    let allowed_set: HashSet<&str> = allowed.iter().copied().collect();
    let mut unknown: Vec<&str> = query
        .keys()
        .map(String::as_str)
        .filter(|k| !allowed_set.contains(k))
        .collect();
    if !unknown.is_empty() {
        unknown.sort_unstable();
        return Err(ApiError::Validation(format!(
            "Unsupported query field: {}",
            unknown[0]
        )));
    }
    Ok(())
}

fn query_value(query: &HashMap<String, Vec<String>>, name: &str, default: &str) -> ApiResult<String> {
    match query.get(name) {
        None => Ok(default.to_string()),
        Some(vals) if vals.len() == 1 => Ok(vals[0].clone()),
        Some(_) => Err(ApiError::Validation(format!(
            "{name} must be supplied once"
        ))),
    }
}

fn query_int(
    query: &HashMap<String, Vec<String>>,
    name: &str,
    default: i64,
    positive: bool,
) -> ApiResult<i64> {
    let raw = query_value(query, name, &default.to_string())?;
    let val: i64 = raw
        .parse()
        .map_err(|_| ApiError::Validation(format!("{name} must be an integer")))?;
    if positive && val <= 0 {
        return Err(ApiError::Validation(format!("{name} must be positive")));
    }
    if val < 0 {
        return Err(ApiError::Validation(format!("{name} must be non-negative")));
    }
    Ok(val)
}

fn parse_route_id(raw: &str, name: &str) -> ApiResult<i64> {
    let val: i64 = raw
        .parse()
        .map_err(|_| ApiError::Validation(format!("{name} must be an integer")))?;
    if val <= 0 {
        return Err(ApiError::Validation(format!("{name} must be positive")));
    }
    Ok(val)
}

async fn read_json_object(req: Request<Body>) -> ApiResult<Map<String, Value>> {
    let ct = req
        .headers()
        .get(header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    let media_type = ct.split(';').next().unwrap_or("").trim().to_ascii_lowercase();
    if media_type != "application/json" {
        return Err(ApiError::Validation(
            "Content-Type must be application/json".to_string(),
        ));
    }

    if let Some(cl_hdr) = req.headers().get(header::CONTENT_LENGTH) {
        let cl_str = cl_hdr
            .to_str()
            .map_err(|_| ApiError::Validation("Content-Length is required".to_string()))?;
        let cl: usize = cl_str
            .parse()
            .map_err(|_| ApiError::Validation("Content-Length is required".to_string()))?;
        if cl > MAX_BODY_BYTES {
            return Err(ApiError::Validation(
                "Request body is too large".to_string(),
            ));
        }
    }

    let bytes = axum::body::to_bytes(req.into_body(), MAX_BODY_BYTES + 1)
        .await
        .map_err(|_| ApiError::Validation("Request body is too large".to_string()))?;
    if bytes.len() > MAX_BODY_BYTES {
        return Err(ApiError::Validation(
            "Request body is too large".to_string(),
        ));
    }

    let payload: Value = serde_json::from_slice(&bytes)
        .map_err(|_| ApiError::Validation("Invalid JSON body".to_string()))?;
    match payload {
        Value::Object(map) => Ok(map),
        _ => Err(ApiError::Validation(
            "JSON body must be an object".to_string(),
        )),
    }
}

fn check_fields(body: &Map<String, Value>, required: &[&str], optional: &[&str]) -> ApiResult<()> {
    let mut missing: Vec<&str> = required
        .iter()
        .copied()
        .filter(|k| !body.contains_key(*k))
        .collect();
    if !missing.is_empty() {
        missing.sort_unstable();
        return Err(ApiError::Validation(format!(
            "Missing field: {}",
            missing[0]
        )));
    }
    let allowed: HashSet<&str> = required.iter().chain(optional.iter()).copied().collect();
    let mut unknown: Vec<&str> = body
        .keys()
        .map(String::as_str)
        .filter(|k| !allowed.contains(k))
        .collect();
    if !unknown.is_empty() {
        unknown.sort_unstable();
        return Err(ApiError::Validation(format!(
            "Unsupported field: {}",
            unknown[0]
        )));
    }
    Ok(())
}

fn get_string(body: &Map<String, Value>, name: &str, nonempty: bool) -> ApiResult<String> {
    let Some(Value::String(s)) = body.get(name) else {
        return Err(ApiError::Validation(format!("{name} must be a string")));
    };
    if nonempty && s.trim().is_empty() {
        return Err(ApiError::Validation(format!("{name} must not be empty")));
    }
    Ok(s.clone())
}

fn get_bool(body: &Map<String, Value>, name: &str) -> ApiResult<bool> {
    match body.get(name) {
        Some(Value::Bool(b)) => Ok(*b),
        _ => Err(ApiError::Validation(format!("{name} must be a boolean"))),
    }
}

fn get_number(body: &Map<String, Value>, name: &str) -> ApiResult<f64> {
    match body.get(name) {
        Some(Value::Number(n)) => n
            .as_f64()
            .filter(|v| v.is_finite())
            .ok_or_else(|| ApiError::Validation(format!("{name} must be a number"))),
        _ => Err(ApiError::Validation(format!("{name} must be a number"))),
    }
}

fn get_int(body: &Map<String, Value>, name: &str, positive: bool) -> ApiResult<i64> {
    let val = match body.get(name) {
        Some(Value::Number(n)) => n
            .as_i64()
            .ok_or_else(|| ApiError::Validation(format!("{name} must be an integer")))?,
        _ => return Err(ApiError::Validation(format!("{name} must be an integer"))),
    };
    if positive && val <= 0 {
        return Err(ApiError::Validation(format!("{name} must be positive")));
    }
    if val < 0 {
        return Err(ApiError::Validation(format!("{name} must be non-negative")));
    }
    Ok(val)
}

fn get_int_list(body: &Map<String, Value>, name: &str, positive: bool) -> ApiResult<Vec<i64>> {
    let Some(Value::Array(arr)) = body.get(name) else {
        return Err(ApiError::Validation(format!("{name} must be an array")));
    };
    let mut out = Vec::with_capacity(arr.len());
    for v in arr {
        let Some(n) = v.as_i64() else {
            return Err(ApiError::Validation(format!(
                "{name} must contain integers"
            )));
        };
        if positive && n <= 0 {
            return Err(ApiError::Validation(format!(
                "{name} must contain positive integers"
            )));
        }
        if n < 0 {
            return Err(ApiError::Validation(format!(
                "{name} must contain non-negative integers"
            )));
        }
        out.push(n);
    }
    Ok(out)
}

fn get_string_list(body: &Map<String, Value>, name: &str) -> ApiResult<Vec<String>> {
    let Some(Value::Array(arr)) = body.get(name) else {
        return Err(ApiError::Validation(format!(
            "{name} must be an array of strings"
        )));
    };
    let mut out = Vec::with_capacity(arr.len());
    for v in arr {
        let Some(s) = v.as_str() else {
            return Err(ApiError::Validation(format!(
                "{name} must be an array of strings"
            )));
        };
        out.push(s.to_string());
    }
    Ok(out)
}

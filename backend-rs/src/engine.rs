use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Instant;

use image::{imageops::FilterType, Rgb, RgbImage};
use ndarray::Array4;
use ort::execution_providers::{CPUExecutionProvider, OpenVINOExecutionProvider};
use ort::session::{builder::GraphOptimizationLevel, Session};
use ort::value::TensorRef;

use crate::config::{home_dir, is_any_video_path};
use crate::error::{ApiError, ApiResult};
use crate::math::{
    calculate_quality_score, compute_iou, cosine_distance, estimate_pose_from_5kps, l2_normalize,
    warp_face_112x112, DetectedFace,
};

pub const MODEL_VERSION_TAG: &str = "bgr-v1";

static ORT_INIT: OnceLock<Result<(), String>> = OnceLock::new();

fn find_ort_dylib() -> Option<PathBuf> {
    if let Ok(explicit) = std::env::var("ORT_DYLIB_PATH") {
        let p = PathBuf::from(explicit.trim());
        if p.is_file() {
            return Some(p);
        }
    }

    let mut search_dirs: Vec<PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            search_dirs.push(dir.join("lib"));
            search_dirs.push(dir.to_path_buf());
            if let Some(parent) = dir.parent() {
                search_dirs.push(parent.join("lib"));
                search_dirs.push(parent.join("backend"));
                if let Some(gp) = parent.parent() {
                    search_dirs.push(gp.join(".venv/lib/python3.11/site-packages/onnxruntime/capi"));
                    search_dirs.push(gp.join(".venv/lib/python3.12/site-packages/onnxruntime/capi"));
                }
            }
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        search_dirs.push(cwd.join("lib"));
        search_dirs.push(cwd.join(".venv/lib/python3.11/site-packages/onnxruntime/capi"));
        search_dirs.push(cwd.join("../.venv/lib/python3.11/site-packages/onnxruntime/capi"));
    }
    search_dirs.push(home_dir().join(".facevault/lib"));
    search_dirs.push(PathBuf::from("/usr/lib64"));
    search_dirs.push(PathBuf::from("/usr/lib"));
    search_dirs.push(PathBuf::from("/usr/local/lib"));

    for dir in search_dirs {
        for candidate in [
            "libonnxruntime.so.1.24.1",
            "libonnxruntime.so.1",
            "libonnxruntime.so",
        ] {
            let path = dir.join(candidate);
            if path.is_file() {
                return Some(path);
            }
        }
        if let Ok(entries) = std::fs::read_dir(&dir) {
            for entry in entries.flatten() {
                let name = entry.file_name().to_string_lossy().into_owned();
                if name.starts_with("libonnxruntime.so") && entry.path().is_file() {
                    return Some(entry.path());
                }
            }
        }
    }
    None
}

pub fn ensure_ort_initialized() -> ApiResult<()> {
    let res = ORT_INIT.get_or_init(|| {
        let dylib = find_ort_dylib().ok_or_else(|| {
            "Could not locate libonnxruntime.so. Set ORT_DYLIB_PATH or run ./scripts/setup_linux.sh"
                .to_string()
        })?;
        // Prepend directory of libonnxruntime.so and sibling openvino/libs if present
        ort::init_from(&dylib)
            .map_err(|e| format!("ort::init_from({}) failed: {e}", dylib.display()))?
            .commit();
        Ok(())
    });
    match res {
        Ok(()) => Ok(()),
        Err(msg) => Err(ApiError::internal_msg(msg.clone())),
    }
}

fn find_buffalo_model_dir() -> PathBuf {
    if let Ok(dir) = std::env::var("FACEVAULT_MODEL_DIR") {
        let p = PathBuf::from(dir.trim());
        if p.is_dir() {
            return p;
        }
    }
    home_dir().join(".insightface/models/buffalo_l")
}

fn find_yolo_model_path() -> Option<PathBuf> {
    if let Ok(p) = std::env::var("FACEVAULT_YOLO_MODEL") {
        let path = PathBuf::from(p.trim());
        if path.is_file() {
            return Some(path);
        }
    }
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join("yolov8n.onnx"));
            candidates.push(dir.join("models/yolov8n.onnx"));
            if let Some(parent) = dir.parent() {
                candidates.push(parent.join("yolov8n.onnx"));
                candidates.push(parent.join("models/yolov8n.onnx"));
                if let Some(gp) = parent.parent() {
                    candidates.push(gp.join("models/yolov8n.onnx"));
                    if let Some(ggp) = gp.parent() {
                        candidates.push(ggp.join("models/yolov8n.onnx"));
                    }
                }
            }
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        candidates.push(cwd.join("yolov8n.onnx"));
        candidates.push(cwd.join("models/yolov8n.onnx"));
        candidates.push(cwd.join("backend-rs/models/yolov8n.onnx"));
        candidates.push(cwd.join("../backend-rs/models/yolov8n.onnx"));
    }
    candidates.into_iter().find(|p| p.is_file())
}

fn build_session(model_path: &Path, backend: &str, device_id: i32) -> ApiResult<(Session, String, Vec<String>)> {
    ensure_ort_initialized()?;
    let want_openvino = backend.eq_ignore_ascii_case("openvino");

    if want_openvino {
        let device_candidates: Vec<String> = if device_id > 0 {
            vec![format!("GPU.{device_id}"), "GPU".to_string(), "CPU".to_string()]
        } else if Path::new("/usr/lib64/libze_intel_gpu.so.1").exists()
            || Path::new("/usr/lib64/libigdrcl.so").exists()
        {
            vec!["GPU".to_string(), "CPU".to_string()]
        } else {
            vec!["CPU".to_string()]
        };

        for device_type in device_candidates {
            let ov_attempt: ort::Result<Session> = (|| {
                let b = Session::builder()?;
                let b = b.with_optimization_level(GraphOptimizationLevel::Level3)?;
                let b = b.with_intra_threads(4)?;
                let mut b = b.with_execution_providers([
                    OpenVINOExecutionProvider::default()
                        .with_device_type(&device_type)
                        .build(),
                    CPUExecutionProvider::default().build(),
                ])?;
                b.commit_from_file(model_path)
            })();

            if let Ok(sess) = ov_attempt {
                return Ok((
                    sess,
                    "openvino".to_string(),
                    vec![
                        format!("OpenVINOExecutionProvider({device_type})"),
                        "CPUExecutionProvider".to_string(),
                    ],
                ));
            }
        }
    }

    let cpu_sess = (|| -> ort::Result<Session> {
        let b = Session::builder()?;
        let b = b.with_optimization_level(GraphOptimizationLevel::Level3)?;
        let b = b.with_intra_threads(4)?;
        let mut b = b.with_execution_providers([CPUExecutionProvider::default().build()])?;
        b.commit_from_file(model_path)
    })()
    .map_err(|e| {
        ApiError::internal_msg(format!(
            "ORT session failed for {}: {e}",
            model_path.display()
        ))
    })?;

    Ok((
        cpu_sess,
        "cpu".to_string(),
        vec!["CPUExecutionProvider".to_string()],
    ))
}

pub fn decode_rgb_image(path: &Path) -> Option<RgbImage> {
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();

    if ext == "heic" || ext == "heif" {
        return decode_via_ffmpeg_single_frame(path);
    }

    match image::open(path) {
        Ok(dyn_img) => Some(dyn_img.to_rgb8()),
        Err(_) => decode_via_ffmpeg_single_frame(path),
    }
}

pub fn decode_via_ffmpeg_single_frame(path: &Path) -> Option<RgbImage> {
    let out = Command::new("ffmpeg")
        .args([
            "-v",
            "error",
            "-i",
            &path.to_string_lossy(),
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "png",
            "-",
        ])
        .output()
        .ok()?;
    if !out.status.success() || out.stdout.is_empty() {
        return None;
    }
    image::load_from_memory(&out.stdout).ok().map(|i| i.to_rgb8())
}

pub fn extract_video_frame_at(path: &Path, seconds: f64) -> Option<RgbImage> {
    let ts = format!("{:.3}", seconds.max(0.0));
    let out = Command::new("ffmpeg")
        .args([
            "-v",
            "error",
            "-ss",
            &ts,
            "-i",
            &path.to_string_lossy(),
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "png",
            "-",
        ])
        .output()
        .ok()?;
    if !out.status.success() || out.stdout.is_empty() {
        return None;
    }
    image::load_from_memory(&out.stdout).ok().map(|i| i.to_rgb8())
}

pub fn probe_video_duration(path: &Path) -> Option<f64> {
    let out = Command::new("ffprobe")
        .args([
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            &path.to_string_lossy(),
        ])
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    String::from_utf8_lossy(&out.stdout).trim().parse::<f64>().ok()
}

#[allow(dead_code)]
pub struct VideoFaceSummary {
    pub has_face: bool,
    pub embedding: Option<Vec<f32>>,
    pub bbox: [f32; 4],
    pub det_score: f32,
    pub quality_score: f32,
    pub pose_yaw: Option<f32>,
    pub pose_pitch: Option<f32>,
    pub timestamp_sec: Option<f64>,
    pub face_count: usize,
    pub error: Option<String>,
}

pub struct FaceEngine {
    pub active_backend: String,
    pub active_providers: Vec<String>,
    det_session: Session,
    rec_session: Session,
}

impl FaceEngine {
    pub fn load(backend: &str, device_id: i32) -> ApiResult<Self> {
        let model_dir = find_buffalo_model_dir();
        let det_path = model_dir.join("det_10g.onnx");
        let rec_path = model_dir.join("w600k_r50.onnx");
        if !det_path.is_file() || !rec_path.is_file() {
            return Err(ApiError::internal_msg(format!(
                "InsightFace buffalo_l models missing at {} (need det_10g.onnx & w600k_r50.onnx)",
                model_dir.display()
            )));
        }

        let (det_session, active_backend, active_providers) =
            build_session(&det_path, backend, device_id)?;
        let (rec_session, _, _) = build_session(&rec_path, &active_backend, device_id)?;

        Ok(Self {
            active_backend,
            active_providers,
            det_session,
            rec_session,
        })
    }

    /// Detect faces via SCRFD `det_10g.onnx` and extract 512-d ArcFace embeddings via `w600k_r50.onnx`.
    pub fn detect_faces(&mut self, img: &RgbImage) -> ApiResult<Vec<DetectedFace>> {
        let input_size = 640u32;
        let orig_w = img.width() as f32;
        let orig_h = img.height() as f32;
        if orig_w <= 0.0 || orig_h <= 0.0 {
            return Ok(Vec::new());
        }

        let im_ratio = orig_h / orig_w;
        let (new_w, new_h) = if im_ratio > 1.0 {
            let nh = input_size;
            let nw = ((nh as f32 / im_ratio).round() as u32).max(1).min(input_size);
            (nw, nh)
        } else {
            let nw = input_size;
            let nh = ((nw as f32 * im_ratio).round() as u32).max(1).min(input_size);
            (nw, nh)
        };
        let det_scale = new_h as f32 / orig_h;
        let resized = image::imageops::resize(img, new_w, new_h, FilterType::Triangle);

        // NCHW RGB normalized (px - 127.5) / 128.0, black-padded bottom-right matching InsightFace SCRFD
        let mut tensor = Array4::<f32>::from_elem(
            (1, 3, input_size as usize, input_size as usize),
            -127.5f32 / 128.0f32,
        );
        for y in 0..new_h as usize {
            for x in 0..new_w as usize {
                let p = resized.get_pixel(x as u32, y as u32);
                tensor[[0, 0, y, x]] = (p[0] as f32 - 127.5) / 128.0;
                tensor[[0, 1, y, x]] = (p[1] as f32 - 127.5) / 128.0;
                tensor[[0, 2, y, x]] = (p[2] as f32 - 127.5) / 128.0;
            }
        }

        let det_input_name = self.det_session.inputs()[0].name().to_string();
        let outputs = self
            .det_session
            .run(ort::inputs![det_input_name.as_str() => TensorRef::from_array_view(&tensor).map_err(|e| ApiError::internal_msg(e.to_string()))?])
            .map_err(|e| ApiError::internal_msg(format!("SCRFD inference failed: {e}")))?;

        // 9 outputs: [scores_8, scores_16, scores_32, bboxes_8, bboxes_16, bboxes_32, kps_8, kps_16, kps_32]
        let strides = [8usize, 16, 32];
        let fmc = 3usize;
        let det_thresh = 0.5f32;
        let mut raw_dets: Vec<DetectedFace> = Vec::new();

        for (idx, &stride) in strides.iter().enumerate() {
            let (_, scores) = outputs[idx]
                .try_extract_tensor::<f32>()
                .map_err(|e| ApiError::internal_msg(e.to_string()))?;
            let (_, bboxes) = outputs[idx + fmc]
                .try_extract_tensor::<f32>()
                .map_err(|e| ApiError::internal_msg(e.to_string()))?;
            let (_, kps) = outputs[idx + fmc * 2]
                .try_extract_tensor::<f32>()
                .map_err(|e| ApiError::internal_msg(e.to_string()))?;

            let grid_w = (input_size as usize) / stride;
            let grid_h = (input_size as usize) / stride;
            let num_anchors = 2usize;

            for i in 0..scores.len() {
                let score = scores[i];
                if score < det_thresh {
                    continue;
                }
                let cell = i / num_anchors;
                let gx = cell % grid_w;
                let gy = cell / grid_w;
                if gy >= grid_h {
                    continue;
                }
                let cx = (gx * stride) as f32;
                let cy = (gy * stride) as f32;
                let sf = stride as f32;

                let bi = i * 4;
                let x1 = ((cx - bboxes[bi] * sf) / det_scale).clamp(0.0, orig_w);
                let y1 = ((cy - bboxes[bi + 1] * sf) / det_scale).clamp(0.0, orig_h);
                let x2 = ((cx + bboxes[bi + 2] * sf) / det_scale).clamp(0.0, orig_w);
                let y2 = ((cy + bboxes[bi + 3] * sf) / det_scale).clamp(0.0, orig_h);

                let ki = i * 10;
                let mut pts = [[0.0f32; 2]; 5];
                for p_idx in 0..5 {
                    pts[p_idx][0] = (cx + kps[ki + p_idx * 2] * sf) / det_scale;
                    pts[p_idx][1] = (cy + kps[ki + p_idx * 2 + 1] * sf) / det_scale;
                }
                let pose = estimate_pose_from_5kps(&pts);
                raw_dets.push(DetectedFace {
                    bbox: [x1, y1, x2, y2],
                    det_score: score,
                    kps: pts,
                    embedding: None,
                    pose: Some(pose),
                });
            }
        }
        drop(outputs);

        // Standard NMS at IoU 0.4
        raw_dets.sort_by(|a, b| {
            b.det_score
                .partial_cmp(&a.det_score)
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        let mut kept: Vec<DetectedFace> = Vec::new();
        for cand in raw_dets {
            if kept.iter().all(|k| compute_iou(cand.bbox, k.bbox) <= 0.4) {
                kept.push(cand);
            }
        }

        // Extract 512-d ArcFace embedding for each detected face
        let rec_input_name = self.rec_session.inputs()[0].name().to_string();
        for face in &mut kept {
            let aligned = warp_face_112x112(img, &face.kps);
            let mut rec_tensor = Array4::<f32>::zeros((1, 3, 112, 112));
            for y in 0..112usize {
                for x in 0..112usize {
                    let p = aligned.get_pixel(x as u32, y as u32);
                    rec_tensor[[0, 0, y, x]] = (p[0] as f32 - 127.5) / 127.5;
                    rec_tensor[[0, 1, y, x]] = (p[1] as f32 - 127.5) / 127.5;
                    rec_tensor[[0, 2, y, x]] = (p[2] as f32 - 127.5) / 127.5;
                }
            }
            let rec_out = self
                .rec_session
                .run(ort::inputs![rec_input_name.as_str() => TensorRef::from_array_view(&rec_tensor).map_err(|e| ApiError::internal_msg(e.to_string()))?])
                .map_err(|e| ApiError::internal_msg(format!("ArcFace inference failed: {e}")))?;
            let (_, emb_slice) = rec_out[0]
                .try_extract_tensor::<f32>()
                .map_err(|e| ApiError::internal_msg(e.to_string()))?;
            face.embedding = Some(l2_normalize(emb_slice));
        }

        Ok(kept)
    }

    pub fn analyze_image_primary(&mut self, path: &Path) -> ApiResult<Option<DetectedFace>> {
        if is_any_video_path(path) {
            let summaries = self.analyze_video_faces(path);
            if let Some(first) = summaries.into_iter().find(|s| s.has_face && s.embedding.is_some()) {
                return Ok(Some(DetectedFace {
                    bbox: first.bbox,
                    det_score: first.det_score,
                    kps: [[0.0; 2]; 5],
                    embedding: first.embedding,
                    pose: match (first.pose_pitch, first.pose_yaw) {
                        (Some(p), Some(y)) => Some((p, y)),
                        _ => None,
                    },
                }));
            }
            return Ok(None);
        }
        let Some(img) = decode_rgb_image(path) else {
            return Ok(None);
        };
        let faces = self.detect_faces(&img)?;
        let primary = faces.into_iter().max_by(|a, b| {
            let area_a = (a.bbox[2] - a.bbox[0]).abs() * (a.bbox[3] - a.bbox[1]).abs();
            let area_b = (b.bbox[2] - b.bbox[0]).abs() * (b.bbox[3] - b.bbox[1]).abs();
            area_a
                .partial_cmp(&area_b)
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        Ok(primary)
    }

    /// Sample up to 8 keyframes from a video via `ffprobe`/`ffmpeg` and group distinct identities.
    pub fn analyze_video_faces(&mut self, path: &Path) -> Vec<VideoFaceSummary> {
        let duration = probe_video_duration(path).unwrap_or(0.0);
        let sample_times: Vec<f64> = if duration > 0.5 {
            [0.05, 0.15, 0.28, 0.42, 0.56, 0.70, 0.84, 0.95]
                .iter()
                .map(|r| duration * r)
                .collect()
        } else {
            vec![0.0]
        };

        let mut frames_read = 0usize;
        let mut all_faces: Vec<(DetectedFace, f32, f64)> = Vec::new();
        for ts in sample_times {
            if let Some(frame) = extract_video_frame_at(path, ts) {
                frames_read += 1;
                if let Ok(faces) = self.detect_faces(&frame) {
                    for f in faces {
                        if f.embedding.is_some() {
                            let q = calculate_quality_score(
                                &frame,
                                f.bbox,
                                f.pose.map(|(p, y)| (y, p)),
                            );
                            all_faces.push((f, q, ts));
                        }
                    }
                }
            }
        }

        if frames_read == 0 {
            return vec![VideoFaceSummary {
                has_face: false,
                embedding: None,
                bbox: [0.0; 4],
                det_score: 0.0,
                quality_score: 0.0,
                pose_yaw: None,
                pose_pitch: None,
                timestamp_sec: None,
                face_count: 0,
                error: Some(format!("Unable to decode video: {}", path.display())),
            }];
        }

        if all_faces.is_empty() {
            return Vec::new();
        }

        // Greedy identity clustering across video frames (cosine distance <= 0.48 against any
        // member in the group so varying angles/expressions of the same person stay grouped).
        let mut groups: Vec<Vec<(DetectedFace, f32, f64)>> = Vec::new();
        for item in all_faces {
            let emb = item.0.embedding.as_ref().unwrap();
            let mut matched = false;
            for group in &mut groups {
                if group
                    .iter()
                    .any(|m| cosine_distance(emb, m.0.embedding.as_ref().unwrap()) <= 0.48)
                {
                    group.push(item.clone());
                    matched = true;
                    break;
                }
            }
            if !matched {
                groups.push(vec![item]);
            }
        }

        groups
            .into_iter()
            .map(|group| {
                let count = group.len();
                let best = group
                    .into_iter()
                    .max_by(|a, b| {
                        let sa = a.1 + a.0.det_score * 0.2;
                        let sb = b.1 + b.0.det_score * 0.2;
                        sa.partial_cmp(&sb).unwrap_or(std::cmp::Ordering::Equal)
                    })
                    .unwrap();
                VideoFaceSummary {
                    has_face: true,
                    embedding: best.0.embedding,
                    bbox: best.0.bbox,
                    det_score: best.0.det_score,
                    quality_score: best.1,
                    pose_yaw: best.0.pose.map(|(_, y)| y),
                    pose_pitch: best.0.pose.map(|(p, _)| p),
                    timestamp_sec: Some(best.2),
                    face_count: count,
                    error: None,
                }
            })
            .collect()
    }

    pub fn run_benchmark(&mut self) -> ApiResult<f64> {
        let dummy = RgbImage::new(640, 640);
        for _ in 0..3 {
            let _ = self.detect_faces(&dummy)?;
        }
        let start = Instant::now();
        for _ in 0..10 {
            let _ = self.detect_faces(&dummy)?;
        }
        let elapsed = start.elapsed().as_secs_f64();
        let per_iter = if elapsed > 0.0 { elapsed / 10.0 } else { 0.001 };
        Ok(1.0 / per_iter)
    }
}

#[allow(dead_code)]
pub struct YoloEngine {
    session: Option<Session>,
    pub active_provider: Option<String>,
}

impl YoloEngine {
    pub fn load(backend: &str, device_id: i32) -> Self {
        let Some(model_path) = find_yolo_model_path() else {
            return Self {
                session: None,
                active_provider: None,
            };
        };
        match build_session(&model_path, backend, device_id) {
            Ok((sess, _, providers)) => Self {
                session: Some(sess),
                active_provider: providers.into_iter().next(),
            },
            Err(_) => Self {
                session: None,
                active_provider: None,
            },
        }
    }

    /// Detect person bodies (`[x1, y1, x2, y2, confidence]`) using `yolov8n.onnx`.
    pub fn detect_bodies(&mut self, img: &RgbImage) -> Vec<[f32; 5]> {
        let Some(ref mut sess) = self.session else {
            return Vec::new();
        };
        let input_size = 640u32;
        let orig_w = img.width() as f32;
        let orig_h = img.height() as f32;
        if orig_w <= 0.0 || orig_h <= 0.0 {
            return Vec::new();
        }
        let scale = (input_size as f32 / orig_w).min(input_size as f32 / orig_h);
        let new_w = ((orig_w * scale).round() as u32).max(1).min(input_size);
        let new_h = ((orig_h * scale).round() as u32).max(1).min(input_size);
        let pad_x = (input_size - new_w) / 2;
        let pad_y = (input_size - new_h) / 2;

        let resized = image::imageops::resize(img, new_w, new_h, FilterType::Triangle);
        let mut padded = RgbImage::from_pixel(input_size, input_size, Rgb([114, 114, 114]));
        image::imageops::overlay(&mut padded, &resized, pad_x as i64, pad_y as i64);

        let mut tensor = Array4::<f32>::zeros((1, 3, input_size as usize, input_size as usize));
        for y in 0..input_size as usize {
            for x in 0..input_size as usize {
                let p = padded.get_pixel(x as u32, y as u32);
                tensor[[0, 0, y, x]] = p[0] as f32 / 255.0;
                tensor[[0, 1, y, x]] = p[1] as f32 / 255.0;
                tensor[[0, 2, y, x]] = p[2] as f32 / 255.0;
            }
        }

        let input_name = sess.inputs()[0].name().to_string();
        let Ok(view) = TensorRef::from_array_view(&tensor) else {
            return Vec::new();
        };
        let Ok(outputs) = sess.run(ort::inputs![input_name.as_str() => view]) else {
            return Vec::new();
        };
        let Ok((shape, data)) = outputs[0].try_extract_tensor::<f32>() else {
            return Vec::new();
        };
        if shape.len() != 3 || shape[1] < 5 {
            return Vec::new();
        }
        let num_preds = shape[2] as usize;
        let mut cands: Vec<[f32; 5]> = Vec::new();

        for i in 0..num_preds {
            let conf = data[4 * num_preds + i];
            if conf < 0.25 {
                continue;
            }
            let cx = data[i];
            let cy = data[num_preds + i];
            let bw = data[2 * num_preds + i];
            let bh = data[3 * num_preds + i];
            let x1 = ((cx - bw * 0.5 - pad_x as f32) / scale).clamp(0.0, orig_w);
            let y1 = ((cy - bh * 0.5 - pad_y as f32) / scale).clamp(0.0, orig_h);
            let x2 = ((cx + bw * 0.5 - pad_x as f32) / scale).clamp(0.0, orig_w);
            let y2 = ((cy + bh * 0.5 - pad_y as f32) / scale).clamp(0.0, orig_h);
            cands.push([x1, y1, x2, y2, conf]);
        }

        cands.sort_by(|a, b| b[4].partial_cmp(&a[4]).unwrap_or(std::cmp::Ordering::Equal));
        let mut kept: Vec<[f32; 5]> = Vec::new();
        for c in cands {
            if kept
                .iter()
                .all(|k| compute_iou([c[0], c[1], c[2], c[3]], [k[0], k[1], k[2], k[3]]) <= 0.45)
            {
                kept.push(c);
            }
        }
        kept
    }
}

pub struct EnginePair {
    pub face: FaceEngine,
    pub yolo: YoloEngine,
}

pub struct InferenceEngineCache {
    inner: Mutex<Option<((String, i32), Arc<Mutex<EnginePair>>)>>,
}

pub fn lock_unpoisoned<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

impl InferenceEngineCache {
    pub fn new() -> Self {
        Self {
            inner: Mutex::new(None),
        }
    }

    pub fn get(&self, backend: &str, device_id: i32) -> ApiResult<Arc<Mutex<EnginePair>>> {
        let key = (backend.to_ascii_lowercase(), device_id);
        let mut guard = lock_unpoisoned(&self.inner);
        if let Some((ref k, ref pair)) = *guard {
            if *k == key {
                return Ok(Arc::clone(pair));
            }
        }
        let face = FaceEngine::load(&key.0, device_id)?;
        let yolo = YoloEngine::load(&key.0, device_id);
        let pair = Arc::new(Mutex::new(EnginePair { face, yolo }));
        *guard = Some((key, Arc::clone(&pair)));
        Ok(pair)
    }

    pub fn invalidate(&self) {
        let mut guard = lock_unpoisoned(&self.inner);
        *guard = None;
    }
}

pub fn detect_linux_hardware_name() -> String {
    if let Ok(out) = Command::new("lspci").output() {
        if out.status.success() {
            let stdout = String::from_utf8_lossy(&out.stdout);
            let mut gpus = Vec::new();
            for line in stdout.lines() {
                let lower = line.to_ascii_lowercase();
                if lower.contains("vga compatible controller")
                    || lower.contains("3d controller")
                    || lower.contains("display controller")
                {
                    let mut parts = line.splitn(3, ':');
                    let _ = parts.next();
                    let _ = parts.next();
                    let name = parts.next().unwrap_or(line).trim();
                    if !name.is_empty() {
                        gpus.push(name.to_string());
                    }
                }
            }
            for g in &gpus {
                let low = g.to_ascii_lowercase();
                if low.contains("arc") || low.contains("dg2") || low.contains("nvidia") || low.contains("radeon") {
                    return g.clone();
                }
            }
            if let Some(first) = gpus.into_iter().next() {
                return first;
            }
        }
    }
    if let Ok(cpuinfo) = std::fs::read_to_string("/proc/cpuinfo") {
        for line in cpuinfo.lines() {
            if line.to_ascii_lowercase().starts_with("model name") {
                if let Some((_, val)) = line.split_once(':') {
                    return val.trim().to_string();
                }
            }
        }
    }
    "Linux Compute Device".to_string()
}

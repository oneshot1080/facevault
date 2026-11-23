use std::collections::HashMap;
use std::path::{Component, Path, PathBuf};

use rusqlite::{params, Connection, OptionalExtension};

use crate::error::{ApiError, ApiResult};

pub const DEFAULT_MAX_EXEMPLARS: usize = 16;
pub const DEFAULT_SUBCLUSTER_SPLIT_THRESHOLD: f32 = 0.44;
pub const GPU_BACKENDS: &[&str] = &["openvino", "cpu"];

pub const IMAGE_EXTENSIONS: &[&str] = &[
    "jpg", "jpeg", "png", "bmp", "webp", "tiff", "tif", "heic", "heif",
];

pub const VIDEO_EXTENSIONS: &[&str] = &[
    "mp4", "avi", "mov", "mkv", "flv", "webm", "wmv", "m4v", "mpg", "mpeg", "3gp",
];

pub const SUPPORTED_SCAN_VIDEO_EXTENSIONS: &[&str] = &["mp4", "avi", "mov", "mkv", "flv"];

pub fn home_dir() -> PathBuf {
    std::env::var_os("HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/tmp"))
}

pub fn default_output_dir() -> PathBuf {
    home_dir().join("Downloads").join("TONG_HOP_ANH")
}

pub fn default_staging_preview_dir() -> PathBuf {
    home_dir().join(".facevault").join("staging-previews")
}

pub fn default_db_path() -> PathBuf {
    home_dir().join(".facevault").join("facevault.db")
}

pub fn is_image_path(path: &Path) -> bool {
    path.extension()
        .and_then(|e| e.to_str())
        .map(|e| IMAGE_EXTENSIONS.contains(&e.to_ascii_lowercase().as_str()))
        .unwrap_or(false)
}

pub fn is_scan_video_path(path: &Path) -> bool {
    path.extension()
        .and_then(|e| e.to_str())
        .map(|e| SUPPORTED_SCAN_VIDEO_EXTENSIONS.contains(&e.to_ascii_lowercase().as_str()))
        .unwrap_or(false)
}

pub fn is_any_video_path(path: &Path) -> bool {
    path.extension()
        .and_then(|e| e.to_str())
        .map(|e| VIDEO_EXTENSIONS.contains(&e.to_ascii_lowercase().as_str()))
        .unwrap_or(false)
}

pub fn is_supported_media_path(path: &Path) -> bool {
    is_image_path(path) || is_scan_video_path(path)
}

pub fn default_value(key: &str) -> Option<String> {
    match key {
        "output_dir" => Some(default_output_dir().to_string_lossy().into_owned()),
        "staging_preview_dir" => Some(default_staging_preview_dir().to_string_lossy().into_owned()),
        "threshold_preset" => Some("normal".to_string()),
        "gpu_backend" => Some("openvino".to_string()),
        "gpu_device_id" => Some("0".to_string()),
        "unknown_subdir" => Some("Unknown".to_string()),
        "new_faces_subdir" => Some("New_Faces".to_string()),
        "no_face_subdir" => Some("No_Face".to_string()),
        "scan_depth" => Some("all".to_string()),
        "max_exemplars" => Some(DEFAULT_MAX_EXEMPLARS.to_string()),
        "subcluster_split_threshold" => Some(format!("{DEFAULT_SUBCLUSTER_SPLIT_THRESHOLD}")),
        _ => None,
    }
}

pub fn is_supported_setting_key(key: &str) -> bool {
    matches!(
        key,
        "output_dir"
            | "threshold_preset"
            | "gpu_backend"
            | "gpu_device_id"
            | "unknown_subdir"
            | "new_faces_subdir"
            | "no_face_subdir"
            | "scan_depth"
            | "max_exemplars"
            | "subcluster_split_threshold"
            | "staging_preview_dir"
            | "watched_folders"
            | "exclude_folders"
    )
}

/// Normalize a path cleanly without requiring it to exist on disk.
pub fn normalized_path(raw: impl AsRef<Path>) -> PathBuf {
    let raw_str = raw.as_ref().to_string_lossy();
    let expanded = if let Some(rest) = raw_str.strip_prefix("~/") {
        home_dir().join(rest)
    } else if raw_str == "~" {
        home_dir()
    } else {
        raw.as_ref().to_path_buf()
    };

    if let Ok(canon) = std::fs::canonicalize(&expanded) {
        return canon;
    }

    let abs = if expanded.is_absolute() {
        expanded
    } else {
        std::env::current_dir()
            .unwrap_or_else(|_| PathBuf::from("/"))
            .join(expanded)
    };

    // Canonicalize the deepest existing ancestor so symlinks like /var -> /private/var match
    let mut existing = abs.clone();
    let mut tail: Vec<std::ffi::OsString> = Vec::new();
    while !existing.exists() {
        if let Some(name) = existing.file_name() {
            tail.push(name.to_os_string());
            if !existing.pop() {
                break;
            }
        } else {
            break;
        }
    }
    let mut base = std::fs::canonicalize(&existing).unwrap_or(existing);
    for part in tail.into_iter().rev() {
        base.push(part);
    }

    // Lexical clean of `.` and `..`
    let mut out = PathBuf::new();
    for comp in base.components() {
        match comp {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            other => out.push(other.as_os_str()),
        }
    }
    out
}

pub fn paths_overlap(left: impl AsRef<Path>, right: impl AsRef<Path>) -> bool {
    let a = normalized_path(left);
    let b = normalized_path(right);
    a == b || a.starts_with(&b) || b.starts_with(&a)
}

pub fn validate_setting(key: &str, value: &str) -> ApiResult<String> {
    if !is_supported_setting_key(key) {
        return Err(ApiError::Validation(format!("Unsupported setting: {key}")));
    }
    let text = value.trim();
    match key {
        "output_dir" | "staging_preview_dir" => {
            if text.is_empty() {
                return Err(ApiError::Validation(format!("{key} must not be empty")));
            }
            Ok(normalized_path(text).to_string_lossy().into_owned())
        }
        "threshold_preset" => {
            if !matches!(text, "strict" | "normal" | "loose") {
                return Err(ApiError::Validation(
                    "threshold_preset must be one of: strict, normal, loose".to_string(),
                ));
            }
            Ok(text.to_string())
        }
        "gpu_backend" => {
            if !GPU_BACKENDS.contains(&text) {
                return Err(ApiError::Validation(format!(
                    "gpu_backend must be one of: {}",
                    GPU_BACKENDS.join(", ")
                )));
            }
            Ok(text.to_string())
        }
        "gpu_device_id" => match text.parse::<i64>() {
            Ok(v) if v >= 0 => Ok(v.to_string()),
            _ => Err(ApiError::Validation(
                "gpu_device_id must be a non-negative integer".to_string(),
            )),
        },
        "scan_depth" => {
            if !matches!(text, "all" | "top" | "0" | "1" | "2" | "3") {
                return Err(ApiError::Validation(
                    "scan_depth must be all, top, or an integer from 1 to 3".to_string(),
                ));
            }
            Ok(text.to_string())
        }
        "watched_folders" | "exclude_folders" => {
            let paths: Vec<String> = text
                .split(',')
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(|p| normalized_path(p).to_string_lossy().into_owned())
                .collect();
            Ok(paths.join(","))
        }
        "max_exemplars" => match text.parse::<i64>() {
            Ok(v) if (4..=64).contains(&v) => Ok(v.to_string()),
            _ => Err(ApiError::Validation(
                "max_exemplars must be an integer between 4 and 64".to_string(),
            )),
        },
        "subcluster_split_threshold" => match text.parse::<f64>() {
            Ok(v) if v.is_finite() && (0.20..=0.60).contains(&v) => Ok(v.to_string()),
            _ => Err(ApiError::Validation(
                "subcluster_split_threshold must be a float between 0.20 and 0.60".to_string(),
            )),
        },
        _ => Ok(text.to_string()),
    }
}

pub fn validate_folder_sets(
    watched: &[String],
    excluded: &[String],
    output_dir: Option<&str>,
) -> ApiResult<()> {
    let watched_paths: Vec<PathBuf> = watched
        .iter()
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .map(normalized_path)
        .collect();
    let excluded_paths: Vec<PathBuf> = excluded
        .iter()
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .map(normalized_path)
        .collect();

    for w in &watched_paths {
        for e in &excluded_paths {
            if paths_overlap(w, e) {
                return Err(ApiError::Validation(format!(
                    "watched and excluded folders overlap: {} / {}",
                    w.display(),
                    e.display()
                )));
            }
        }
    }

    if let Some(out) = output_dir.map(str::trim).filter(|s| !s.is_empty()) {
        let out_path = normalized_path(out);
        if watched_paths.iter().any(|w| paths_overlap(&out_path, w)) {
            return Err(ApiError::Validation(
                "output directory must not overlap a watched folder".to_string(),
            ));
        }
    }
    Ok(())
}

pub fn parse_scan_depth(value: Option<&str>) -> Option<usize> {
    let raw = value.unwrap_or("all").trim().to_ascii_lowercase();
    if raw.is_empty() || raw == "all" {
        return None;
    }
    if raw == "top" {
        return Some(0);
    }
    raw.parse::<usize>().ok().or(Some(0))
}

pub struct ConfigStore<'a> {
    conn: &'a Connection,
}

impl<'a> ConfigStore<'a> {
    pub fn new(conn: &'a Connection) -> Self {
        Self { conn }
    }

    pub fn get(&self, key: &str) -> Option<String> {
        let row: Option<String> = self
            .conn
            .query_row(
                "SELECT value FROM app_config WHERE key = ?1",
                params![key],
                |r| r.get(0),
            )
            .optional()
            .ok()
            .flatten();
        row.or_else(|| default_value(key))
    }

    pub fn set(&self, key: &str, value: &str) -> ApiResult<()> {
        self.conn.execute(
            "INSERT INTO app_config (key, value) VALUES (?1, ?2)
             ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            params![key, value],
        )?;
        Ok(())
    }

    pub fn output_dir(&self) -> PathBuf {
        self.get("output_dir")
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(default_output_dir)
    }

    pub fn staging_preview_dir(&self) -> PathBuf {
        self.get("staging_preview_dir")
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(default_staging_preview_dir)
    }

    pub fn gpu_backend(&self) -> String {
        let val = self
            .get("gpu_backend")
            .unwrap_or_else(|| "openvino".to_string())
            .to_ascii_lowercase();
        if GPU_BACKENDS.contains(&val.as_str()) {
            val
        } else {
            "openvino".to_string()
        }
    }

    pub fn gpu_device_id(&self) -> i32 {
        self.get("gpu_device_id")
            .and_then(|v| v.parse::<i32>().ok())
            .filter(|&v| v >= 0)
            .unwrap_or(0)
    }

    pub fn max_exemplars(&self) -> usize {
        self.get("max_exemplars")
            .and_then(|v| v.parse::<usize>().ok())
            .filter(|v| (4..=64).contains(v))
            .unwrap_or(DEFAULT_MAX_EXEMPLARS)
    }

    pub fn subcluster_split_threshold(&self) -> f32 {
        self.get("subcluster_split_threshold")
            .and_then(|v| v.parse::<f32>().ok())
            .filter(|v| v.is_finite() && (0.20..=0.60).contains(v))
            .unwrap_or(DEFAULT_SUBCLUSTER_SPLIT_THRESHOLD)
    }

    #[allow(dead_code)]
    pub fn public_settings_map(&self) -> HashMap<String, String> {
        let mut out = HashMap::new();
        for key in ["output_dir", "threshold_preset", "gpu_backend", "scan_depth"] {
            if let Some(v) = self.get(key) {
                if !v.is_empty() {
                    out.insert(key.to_string(), v);
                }
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_supported_and_rejects_removed_settings() {
        assert_eq!(validate_setting("gpu_backend", "openvino").unwrap(), "openvino");
        assert_eq!(validate_setting("gpu_backend", "cpu").unwrap(), "cpu");
        assert!(validate_setting("gpu_backend", "directml").is_err());
        assert!(validate_setting("refine_trigger_count", "200").is_err());
        assert!(validate_setting("gpu_execution", "true").is_err());
        assert_eq!(validate_setting("max_exemplars", "16").unwrap(), "16");
        assert!(validate_setting("max_exemplars", "3").is_err());
        assert_eq!(validate_setting("scan_depth", "all").unwrap(), "all");
        assert_eq!(validate_setting("scan_depth", "2").unwrap(), "2");
        assert!(validate_setting("scan_depth", "9").is_err());
    }

    #[test]
    fn folder_overlap_validation() {
        assert!(validate_folder_sets(
            &["/tmp/a".to_string()],
            &["/tmp/a/sub".to_string()],
            None
        )
        .is_err());
        assert!(validate_folder_sets(
            &["/tmp/a".to_string()],
            &[],
            Some("/tmp/a/out")
        )
        .is_err());
        assert!(validate_folder_sets(
            &["/tmp/a".to_string()],
            &["/tmp/b".to_string()],
            Some("/tmp/c")
        )
        .is_ok());
    }
}

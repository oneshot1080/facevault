use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::{BufReader, Read};
use std::path::{Component, Path, PathBuf};

use rusqlite::{params, Connection, OptionalExtension};
use serde_json::json;
use sha2::{Digest, Sha256};
use walkdir::WalkDir;

use crate::config::{is_supported_media_path, normalized_path, ConfigStore};
use crate::db::{add_event_log, utc_now_str};
use crate::error::{ApiError, ApiResult};

pub const SYSTEM_DIRECTORIES: &[&str] = &["Unknown", "No_Face", "DoNot_Scan"];

pub fn sha256_file(path: &Path) -> std::io::Result<String> {
    let file = File::open(path)?;
    let mut reader = BufReader::with_capacity(1024 * 1024, file);
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 65536];
    loop {
        let n = reader.read(&mut buf)?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hex::encode(hasher.finalize()))
}

pub fn validate_person_directory_name(
    name: Option<&str>,
    existing_names: &[String],
) -> ApiResult<String> {
    let value = name.unwrap_or("").trim();
    if value.is_empty()
        || value == "."
        || value == ".."
        || value.ends_with('.')
        || value.ends_with(' ')
        || value.chars().any(|c| {
            matches!(c, '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*')
                || (c as u32) < 0x20
        })
    {
        return Err(ApiError::Validation("invalid person folder name".to_string()));
    }

    let lower = value.to_lowercase();
    if SYSTEM_DIRECTORIES
        .iter()
        .any(|d| d.to_lowercase() == lower)
    {
        return Err(ApiError::Validation("reserved person folder name".to_string()));
    }

    if existing_names.iter().any(|e| e.to_lowercase() == lower) {
        return Err(ApiError::Validation(
            "person folder already exists".to_string(),
        ));
    }

    Ok(value.to_string())
}

fn abs_lexical(path: &Path) -> PathBuf {
    let raw = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir()
            .unwrap_or_else(|_| PathBuf::from("/"))
            .join(path)
    };
    let mut out = PathBuf::new();
    for comp in raw.components() {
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

/// Hard `DoNot_Scan` boundary guard, following every symlink component safely.
pub fn is_forbidden_path(path: impl AsRef<Path>, output_dir: impl AsRef<Path>) -> bool {
    let forbidden = abs_lexical(output_dir.as_ref()).join("DoNot_Scan");
    let candidate = abs_lexical(path.as_ref());
    if candidate.starts_with(&forbidden) {
        return true;
    }

    let mut current = PathBuf::from("/");
    let mut pending: Vec<std::ffi::OsString> = candidate
        .components()
        .filter_map(|c| match c {
            Component::Normal(os) => Some(os.to_os_string()),
            _ => None,
        })
        .collect();
    let mut seen: HashSet<PathBuf> = HashSet::new();

    while !pending.is_empty() {
        let next = pending.remove(0);
        current.push(next);
        if current.starts_with(&forbidden) {
            return true;
        }
        if let Ok(target) = fs::read_link(&current) {
            if !seen.insert(current.clone()) {
                return true;
            }
            let resolved = if target.is_absolute() {
                abs_lexical(&target)
            } else {
                abs_lexical(&current.parent().unwrap_or(Path::new("/")).join(target))
            };
            current = PathBuf::from("/");
            let mut rest: Vec<std::ffi::OsString> = resolved
                .components()
                .filter_map(|c| match c {
                    Component::Normal(os) => Some(os.to_os_string()),
                    _ => None,
                })
                .collect();
            rest.extend(pending);
            pending = rest;
        }
    }

    false
}

pub fn managed_scan_exclusions(conn: &Connection, output_dir: &Path) -> ApiResult<HashSet<PathBuf>> {
    let root = normalized_path(output_dir);
    let mut out = HashSet::new();
    for sys in SYSTEM_DIRECTORIES {
        out.insert(root.join(sys));
    }
    let mut stmt = conn.prepare(
        "SELECT display_name FROM persons WHERE status = 'active' AND display_name IS NOT NULL",
    )?;
    for row in stmt.query_map([], |r| r.get::<_, String>(0))? {
        let name = row?;
        if !name.trim().is_empty() {
            out.insert(root.join(name.trim()));
        }
    }
    Ok(out)
}

pub fn move_file_cross_fs(src: &Path, dst: &Path) -> std::io::Result<()> {
    if let Some(parent) = dst.parent() {
        fs::create_dir_all(parent)?;
    }
    match fs::rename(src, dst) {
        Ok(()) => Ok(()),
        Err(err) => {
            // EXDEV cross-device link fallback: copy + remove
            if err.raw_os_error() == Some(libc::EXDEV) {
                fs::copy(src, dst)?;
                fs::remove_file(src)?;
                Ok(())
            } else {
                Err(err)
            }
        }
    }
}

pub fn rename_person_directory(
    conn: &Connection,
    person_id: i64,
    old_display_name: Option<&str>,
    new_name: &str,
    output_dir: &Path,
) -> ApiResult<PathBuf> {
    let root = normalized_path(output_dir);
    let old_name = old_display_name.unwrap_or("").trim();

    let mut existing_names: Vec<String> = Vec::new();
    {
        let mut stmt = conn.prepare(
            "SELECT display_name FROM persons WHERE person_id != ?1 AND status != 'merged' AND display_name IS NOT NULL",
        )?;
        for row in stmt.query_map(params![person_id], |r| r.get::<_, String>(0))? {
            existing_names.push(row?);
        }
    }
    if root.is_dir() {
        if let Ok(entries) = fs::read_dir(&root) {
            for entry in entries.flatten() {
                if entry.path().is_dir() {
                    let name = entry.file_name().to_string_lossy().into_owned();
                    if name.to_lowercase() != old_name.to_lowercase() {
                        existing_names.push(name);
                    }
                }
            }
        }
    }

    let valid_new_name = validate_person_directory_name(Some(new_name), &existing_names)?;
    let old_dir = if old_name.is_empty() {
        None
    } else {
        Some(root.join(old_name))
    };
    let new_dir = root.join(&valid_new_name);

    let mut has_locations_under_old = false;
    if let Some(ref od) = old_dir {
        let mut stmt = conn.prepare("SELECT path FROM photo_locations WHERE person_id = ?1")?;
        for row in stmt.query_map(params![person_id], |r| r.get::<_, String>(0))? {
            if Path::new(&row?).starts_with(od) {
                has_locations_under_old = true;
                break;
            }
        }
    }

    if old_dir.as_ref().map(|d| !d.exists()).unwrap_or(true) {
        if has_locations_under_old {
            return Err(ApiError::Validation(format!(
                "Person directory '{}' does not exist but has photo locations",
                old_dir.unwrap().display()
            )));
        }
        conn.execute(
            "UPDATE persons SET display_name = ?1 WHERE person_id = ?2",
            params![valid_new_name, person_id],
        )?;
        add_event_log(
            conn,
            "person_directory_renamed",
            "user",
            "person",
            person_id,
            &json!({"reason": "rename_person_directory", "old": old_dir.map(|d| d.to_string_lossy().into_owned()), "new": new_dir.to_string_lossy()}),
            Some(&json!({"display_name": old_display_name})),
            Some(&json!({"display_name": valid_new_name, "directory": new_dir.to_string_lossy()})),
            None,
        )?;
        return Ok(new_dir);
    }

    let old_dir = old_dir.unwrap();
    if old_name == valid_new_name {
        return Ok(old_dir);
    }

    let is_case_only = old_name.to_lowercase() == valid_new_name.to_lowercase();
    let inter_dir = if is_case_only {
        Some(root.join(format!(".rename_tmp_{}", uuid::Uuid::new_v4().simple())))
    } else {
        None
    };

    if let Some(ref inter) = inter_dir {
        fs::rename(&old_dir, inter)?;
        if let Err(err) = fs::rename(inter, &new_dir) {
            let _ = fs::rename(inter, &old_dir);
            return Err(err.into());
        }
    } else {
        fs::rename(&old_dir, &new_dir)?;
    }

    // Update descendant PhotoLocation.path and Photo.file_path using prefix filter (no full-table load)
    let old_prefix = format!("{}/%", old_dir.to_string_lossy());
    let old_exact = old_dir.to_string_lossy().into_owned();

    let loc_updates: Vec<(i64, String)> = {
        let mut stmt = conn.prepare(
            "SELECT location_id, path FROM photo_locations WHERE path LIKE ?1 OR path = ?2",
        )?;
        let mut acc = Vec::new();
        for row in stmt.query_map(params![old_prefix, old_exact], |r| {
            Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?))
        })? {
            let (lid, p) = row?;
            if let Ok(rel) = Path::new(&p).strip_prefix(&old_dir) {
                acc.push((lid, new_dir.join(rel).to_string_lossy().into_owned()));
            }
        }
        acc
    };
    for (lid, new_p) in loc_updates {
        conn.execute(
            "UPDATE photo_locations SET path = ?1 WHERE location_id = ?2",
            params![new_p, lid],
        )?;
    }

    let photo_updates: Vec<(i64, String)> = {
        let mut stmt = conn.prepare(
            "SELECT photo_id, file_path FROM photos WHERE file_path LIKE ?1 OR file_path = ?2",
        )?;
        let mut acc = Vec::new();
        for row in stmt.query_map(params![old_prefix, old_exact], |r| {
            Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?))
        })? {
            let (pid, p) = row?;
            if let Ok(rel) = Path::new(&p).strip_prefix(&old_dir) {
                acc.push((pid, new_dir.join(rel).to_string_lossy().into_owned()));
            }
        }
        acc
    };
    for (pid, new_p) in photo_updates {
        conn.execute(
            "UPDATE photos SET file_path = ?1 WHERE photo_id = ?2",
            params![new_p, pid],
        )?;
    }

    conn.execute(
        "UPDATE persons SET display_name = ?1 WHERE person_id = ?2",
        params![valid_new_name, person_id],
    )?;
    add_event_log(
        conn,
        "person_directory_renamed",
        "user",
        "person",
        person_id,
        &json!({"reason": "rename_person_directory", "old": old_dir.to_string_lossy(), "new": new_dir.to_string_lossy()}),
        Some(&json!({"display_name": old_display_name, "directory": old_dir.to_string_lossy()})),
        Some(&json!({"display_name": valid_new_name, "directory": new_dir.to_string_lossy()})),
        None,
    )?;

    Ok(new_dir)
}

/// Merge `source` person's directory into `target` person's directory safely:
/// - Deduplicates group photos already present in `target` by SHA-256 (avoids duplicate `_1` copies
///   and avoids violating `UNIQUE(photo_id, person_id)` on `photo_locations`).
/// - Returns `(old_path, new_path)` for all moved files so callers can record undo state or rollback.
pub fn merge_person_directory(
    conn: &Connection,
    source_id: i64,
    source_name: Option<&str>,
    target_id: i64,
    target_name: Option<&str>,
    output_dir: &Path,
) -> ApiResult<Vec<(String, String)>> {
    let root = normalized_path(output_dir);
    let src_name = source_name.unwrap_or("").trim();
    let tgt_name = target_name.unwrap_or("").trim();
    let src_dir = if src_name.is_empty() {
        None
    } else {
        Some(root.join(src_name))
    };
    let tgt_dir = if tgt_name.is_empty() {
        None
    } else {
        Some(root.join(tgt_name))
    };

    if let Some(ref td) = tgt_dir {
        fs::create_dir_all(td)?;
    }

    // Reassign photo_identity_assignments without creating duplicates
    conn.execute(
        "DELETE FROM photo_identity_assignments
         WHERE person_id = ?1
           AND EXISTS (
               SELECT 1 FROM photo_identity_assignments existing
               WHERE existing.photo_id = photo_identity_assignments.photo_id
                 AND existing.person_id = ?2
                 AND existing.evidence_type = photo_identity_assignments.evidence_type
                 AND existing.face_id IS photo_identity_assignments.face_id
           )",
        params![source_id, target_id],
    )?;
    conn.execute(
        "UPDATE photo_identity_assignments SET person_id = ?1 WHERE person_id = ?2",
        params![target_id, source_id],
    )?;

    let mut moved_files = Vec::new();
    if let (Some(sd), Some(td)) = (src_dir, tgt_dir) {
        if sd.is_dir() && sd != td {
            // Pre-index existing target files by content hash so group photos are deduplicated cleanly
            let mut target_hashes: std::collections::HashMap<String, PathBuf> =
                std::collections::HashMap::new();
            if let Ok(entries) = fs::read_dir(&td) {
                for entry in entries.flatten() {
                    let tp = entry.path();
                    if tp.is_file() {
                        if let Ok(h) = sha256_file(&tp) {
                            target_hashes.entry(h).or_insert(tp);
                        }
                    }
                }
            }

            if let Ok(entries) = fs::read_dir(&sd) {
                for entry in entries.flatten() {
                    let path = entry.path();
                    if !path.is_file() {
                        continue;
                    }
                    let old_s = path.to_string_lossy().into_owned();
                    let src_hash = sha256_file(&path).ok();

                    // Check if target already has this exact photo (e.g., group photo shared by both)
                    if let Some(ref h) = src_hash {
                        if let Some(existing_target_path) = target_hashes.get(h) {
                            let existing_s = existing_target_path.to_string_lossy().into_owned();
                            let _ = fs::remove_file(&path);
                            conn.execute(
                                "DELETE FROM photo_locations WHERE path = ?1",
                                params![old_s],
                            )?;
                            conn.execute(
                                "UPDATE photos SET file_path = ?1 WHERE file_path = ?2",
                                params![existing_s, old_s],
                            )?;
                            continue;
                        }
                    }

                    let mut dest = td.join(entry.file_name());
                    let stem = path.file_stem().and_then(|s| s.to_str()).unwrap_or("file");
                    let ext = path.extension().and_then(|s| s.to_str()).unwrap_or("");
                    let mut counter = 1usize;
                    while dest.exists() {
                        let candidate = if ext.is_empty() {
                            format!("{stem}_{counter}")
                        } else {
                            format!("{stem}_{counter}.{ext}")
                        };
                        dest = td.join(candidate);
                        counter += 1;
                    }

                    move_file_cross_fs(&path, &dest)?;
                    let new_s = dest.to_string_lossy().into_owned();
                    if let Some(h) = src_hash {
                        target_hashes.insert(h, dest.clone());
                    }

                    // Check if photo_locations already has a row for (photo_id, target_id)
                    let loc_photo: Option<i64> = conn
                        .query_row(
                            "SELECT photo_id FROM photo_locations WHERE path = ?1",
                            params![old_s],
                            |r| r.get(0),
                        )
                        .optional()?;
                    if let Some(pid) = loc_photo {
                        let target_loc_exists: bool = conn.query_row(
                            "SELECT EXISTS(SELECT 1 FROM photo_locations WHERE photo_id = ?1 AND person_id = ?2)",
                            params![pid, target_id],
                            |r| r.get(0),
                        )?;
                        if target_loc_exists {
                            conn.execute(
                                "DELETE FROM photo_locations WHERE path = ?1",
                                params![old_s],
                            )?;
                        } else {
                            conn.execute(
                                "UPDATE photo_locations SET path = ?1, person_id = ?2 WHERE path = ?3",
                                params![new_s, target_id, old_s],
                            )?;
                        }
                    }
                    conn.execute(
                        "UPDATE photos SET file_path = ?1 WHERE file_path = ?2",
                        params![new_s, old_s],
                    )?;
                    moved_files.push((old_s, new_s));
                }
            }
            if fs::read_dir(&sd)
                .map(|mut it| it.next().is_none())
                .unwrap_or(false)
            {
                let _ = fs::remove_dir(&sd);
            }
        }
    }
    Ok(moved_files)
}

/// Remove a deleted person's directory:
/// - If a photo also belongs to another active person (group photo), delete only this person's copy.
/// - Otherwise move the file to `Unknown/` (deduplicating by SHA-256) and return moved pairs.
pub fn delete_person_directory(
    conn: &Connection,
    person_id: i64,
    person_name: Option<&str>,
    output_dir: &Path,
) -> ApiResult<Vec<(String, String)>> {
    let root = normalized_path(output_dir);
    let p_name = person_name.unwrap_or("").trim();
    let person_dir = if p_name.is_empty() {
        None
    } else {
        Some(root.join(p_name))
    };
    let unknown_dir = root.join("Unknown");
    fs::create_dir_all(&unknown_dir)?;

    conn.execute(
        "DELETE FROM photo_identity_assignments WHERE person_id = ?1",
        params![person_id],
    )?;

    let mut moved_files = Vec::new();
    if let Some(pd) = person_dir {
        if pd.is_dir() {
            if let Ok(entries) = fs::read_dir(&pd) {
                for entry in entries.flatten() {
                    let path = entry.path();
                    if !path.is_file() {
                        continue;
                    }
                    let old_s = path.to_string_lossy().into_owned();

                    // Check if this photo still has another location belonging to another person
                    let other_loc: Option<(i64, String)> = conn
                        .query_row(
                            "SELECT pl2.photo_id, pl2.path
                             FROM photo_locations pl1
                             JOIN photo_locations pl2 ON pl2.photo_id = pl1.photo_id
                             WHERE pl1.path = ?1 AND pl2.path != ?1 AND pl2.person_id IS NOT NULL
                             LIMIT 1",
                            params![old_s],
                            |r| Ok((r.get(0)?, r.get(1)?)),
                        )
                        .optional()?;

                    if let Some((_pid, fallback_path)) = other_loc {
                        if Path::new(&fallback_path).is_file() {
                            let _ = fs::remove_file(&path);
                            conn.execute(
                                "DELETE FROM photo_locations WHERE path = ?1",
                                params![old_s],
                            )?;
                            conn.execute(
                                "UPDATE photos SET file_path = ?1 WHERE file_path = ?2",
                                params![fallback_path, old_s],
                            )?;
                            continue;
                        }
                    }

                    let mut dest = unknown_dir.join(entry.file_name());
                    let src_hash = sha256_file(&path).ok();
                    let stem = path.file_stem().and_then(|s| s.to_str()).unwrap_or("file");
                    let ext = path.extension().and_then(|s| s.to_str()).unwrap_or("");
                    let mut counter = 1usize;
                    while dest.exists() {
                        if let Some(ref sh) = src_hash {
                            if sha256_file(&dest).ok().as_deref() == Some(sh.as_str()) {
                                break;
                            }
                        }
                        let candidate = if ext.is_empty() {
                            format!("{stem}_{counter}")
                        } else {
                            format!("{stem}_{counter}.{ext}")
                        };
                        dest = unknown_dir.join(candidate);
                        counter += 1;
                    }

                    let new_s = dest.to_string_lossy().into_owned();
                    if dest.exists() {
                        let _ = fs::remove_file(&path);
                    } else {
                        move_file_cross_fs(&path, &dest)?;
                        moved_files.push((old_s.clone(), new_s.clone()));
                    }
                    conn.execute(
                        "UPDATE photo_locations SET path = ?1, person_id = NULL WHERE path = ?2",
                        params![new_s, old_s],
                    )?;
                    conn.execute(
                        "UPDATE photos SET file_path = ?1 WHERE file_path = ?2",
                        params![new_s, old_s],
                    )?;
                }
            }
            if fs::read_dir(&pd)
                .map(|mut it| it.next().is_none())
                .unwrap_or(false)
            {
                let _ = fs::remove_dir(&pd);
            }
        }
    }
    Ok(moved_files)
}

/// Discover pre-sorted person folders inside `output_dir` and register any missing
/// `persons`, `photos`, `photo_locations`, and `photo_identity_assignments` rows.
///
/// Only non-system, non-hidden subdirectories containing at least one supported media file
/// are imported, and files already present in `photo_locations` are skipped without re-hashing.
pub fn sync_output_library_persons(conn: &mut Connection, output_dir: &Path) -> ApiResult<usize> {
    let root = normalized_path(output_dir);
    if !root.is_dir() {
        return Ok(0);
    }

    let cfg = ConfigStore::new(conn);
    let mut system_names: HashSet<String> = SYSTEM_DIRECTORIES
        .iter()
        .map(|s| s.to_ascii_lowercase())
        .collect();
    system_names.insert("new_faces".to_string());
    system_names.insert("others".to_string());
    for key in ["unknown_subdir", "new_faces_subdir", "no_face_subdir"] {
        if let Some(sub) = cfg.get(key) {
            let clean = sub.trim().to_ascii_lowercase();
            if !clean.is_empty() {
                system_names.insert(clean);
            }
        }
    }

    let mut person_by_lower: HashMap<String, i64> = HashMap::new();
    {
        let mut stmt = conn.prepare(
            "SELECT person_id, COALESCE(display_name, '') FROM persons WHERE COALESCE(status, '') != 'merged'",
        )?;
        for row in stmt.query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)))? {
            let (pid, name) = row?;
            let clean = name.trim().to_ascii_lowercase();
            if !clean.is_empty() {
                person_by_lower.entry(clean).or_insert(pid);
            }
        }
    }

    let mut existing_loc_paths: HashSet<String> = HashSet::new();
    {
        let mut stmt = conn.prepare("SELECT path FROM photo_locations")?;
        for p in stmt.query_map([], |r| r.get::<_, String>(0))?.flatten() {
            existing_loc_paths.insert(p);
        }
    }

    let mut photo_by_path: HashMap<String, (i64, String)> = HashMap::new();
    let mut photo_by_hash: HashMap<String, i64> = HashMap::new();
    {
        let mut stmt = conn.prepare("SELECT photo_id, file_path, file_hash FROM photos")?;
        for row in stmt
            .query_map([], |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                ))
            })?
            .flatten()
        {
            photo_by_hash.insert(row.2.clone(), row.0);
            photo_by_path.insert(row.1, (row.0, row.2));
        }
    }

    struct PendingFolder {
        name: String,
        existing_pid: Option<i64>,
        new_files: Vec<PathBuf>,
    }

    let mut pending: Vec<PendingFolder> = Vec::new();
    let Ok(entries) = fs::read_dir(&root) else {
        return Ok(0);
    };
    for entry in entries.flatten() {
        let Ok(ft) = entry.file_type() else {
            continue;
        };
        if !ft.is_dir() {
            continue;
        }
        let dir_name = entry.file_name().to_string_lossy().trim().to_string();
        if dir_name.is_empty() || dir_name.starts_with('.') {
            continue;
        }
        let lower = dir_name.to_ascii_lowercase();
        if system_names.contains(&lower) {
            continue;
        }
        if validate_person_directory_name(Some(&dir_name), &[]).is_err() {
            continue;
        }

        let dir_path = entry.path();
        let mut has_any_media = false;
        let mut new_files = Vec::new();
        for w in WalkDir::new(&dir_path).follow_links(false).into_iter().flatten() {
            if !w.file_type().is_file() {
                continue;
            }
            let p = w.path();
            if !is_supported_media_path(p) {
                continue;
            }
            has_any_media = true;
            let p_str = p.to_string_lossy().into_owned();
            if !existing_loc_paths.contains(&p_str) {
                new_files.push(p.to_path_buf());
            }
        }

        let existing_pid = person_by_lower.get(&lower).copied();
        if (existing_pid.is_none() && has_any_media) || !new_files.is_empty() {
            pending.push(PendingFolder {
                name: dir_name,
                existing_pid,
                new_files,
            });
        }
    }

    if pending.is_empty() {
        return Ok(0);
    }

    let now = utc_now_str();
    let tx = conn.transaction()?;
    let mut linked_count = 0usize;

    for folder in pending {
        let pid = if let Some(id) = folder.existing_pid {
            id
        } else {
            tx.execute(
                "INSERT INTO persons (display_name, status, created_at) VALUES (?1, 'active', ?2)",
                params![folder.name, now],
            )?;
            let new_pid = tx.last_insert_rowid();
            add_event_log(
                &tx,
                "person_created",
                "system",
                "person",
                new_pid,
                &json!({ "reason": "sync_output_library", "folder": folder.name }),
                None,
                Some(&json!({ "person_id": new_pid, "display_name": folder.name })),
                None,
            )?;
            new_pid
        };

        for fp in folder.new_files {
            let fp_str = fp.to_string_lossy().into_owned();
            let (photo_id, fhash, is_canonical) = if let Some((id, hash)) = photo_by_path.get(&fp_str) {
                (*id, hash.clone(), true)
            } else {
                let Ok(hash) = sha256_file(&fp) else {
                    continue;
                };
                if let Some(&existing_id) = photo_by_hash.get(&hash) {
                    (existing_id, hash, false)
                } else {
                    tx.execute(
                        "INSERT INTO photos (file_path, file_hash, imported_at, status) VALUES (?1, ?2, ?3, 'active')",
                        params![fp_str, hash, now],
                    )?;
                    let new_photo_id = tx.last_insert_rowid();
                    photo_by_hash.insert(hash.clone(), new_photo_id);
                    photo_by_path.insert(fp_str.clone(), (new_photo_id, hash.clone()));
                    (new_photo_id, hash, true)
                }
            };

            let role = if is_canonical { "canonical" } else { "person_copy" };
            tx.execute(
                "INSERT OR IGNORE INTO photo_locations (photo_id, path, role, person_id, content_hash, created_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
                params![photo_id, fp_str, role, pid, fhash, now],
            )?;
            tx.execute(
                "INSERT INTO photo_identity_assignments (photo_id, person_id, evidence_type, assignment_method, authority)
                 SELECT ?1, ?2, 'folder_sync', 'manual', 'manual'
                 WHERE NOT EXISTS (
                     SELECT 1 FROM photo_identity_assignments WHERE photo_id = ?1 AND person_id = ?2
                 )",
                params![photo_id, pid],
            )?;
            linked_count += 1;
        }
    }

    tx.commit()?;
    Ok(linked_count)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;
    use tempfile::tempdir;

    #[test]
    fn do_not_scan_and_symlink_boundaries_are_forbidden() {
        let dir = tempdir().unwrap();
        let output = dir.path().join("library");
        let redirected = dir.path().join("redirected");
        fs::create_dir_all(&output).unwrap();
        fs::create_dir_all(&redirected).unwrap();

        assert!(is_forbidden_path(output.join("DoNot_Scan"), &output));
        assert!(is_forbidden_path(output.join("DoNot_Scan/nested/a.jpg"), &output));
        assert!(!is_forbidden_path(output.join("Nhung/a.jpg"), &output));

        symlink(&redirected, output.join("DoNot_Scan")).unwrap();
        assert!(is_forbidden_path(output.join("DoNot_Scan/nested/a.jpg"), &output));
    }

    #[test]
    fn person_name_validation_rejects_reserved_and_collisions() {
        assert!(validate_person_directory_name(Some("Unknown"), &[]).is_err());
        assert!(validate_person_directory_name(Some("DoNot_Scan"), &[]).is_err());
        assert!(validate_person_directory_name(Some("Bad/Name"), &[]).is_err());
        assert!(validate_person_directory_name(Some("NHUNG"), &["Nhung".to_string()]).is_err());
        assert_eq!(
            validate_person_directory_name(Some("Cẩm Nhung"), &["Nhung".to_string()]).unwrap(),
            "Cẩm Nhung"
        );
    }
}

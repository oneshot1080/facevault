use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};

use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::json;

use crate::config::{normalized_path, ConfigStore};
use crate::db::{add_event_log, utc_now_str};
use crate::error::ApiResult;
use crate::library_paths::{
    is_forbidden_path, move_file_cross_fs, sha256_file, validate_person_directory_name,
};
use crate::staging_media::StagingMediaService;

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct FilesystemOperation {
    pub operation_id: String,
    pub source: Option<PathBuf>,
    pub primary_destination: Option<PathBuf>,
    pub copied_destinations: Vec<PathBuf>,
    pub obsolete_locations: Vec<PathBuf>,
    pub desired_destinations: Vec<PathBuf>,
    pub content_hash: Option<String>,
    pub completed: bool,
    pub operation_type: String,
    pub intermediate_path: Option<PathBuf>,
}

pub struct FilesystemOperationJournal {
    pub operations: Vec<FilesystemOperation>,
    pub journal_path: Option<PathBuf>,
}

impl FilesystemOperationJournal {
    pub fn new(journal_path: Option<PathBuf>) -> Self {
        Self {
            operations: Vec::new(),
            journal_path,
        }
    }

    fn persist(&self) {
        let Some(ref path) = self.journal_path else {
            return;
        };
        if self.operations.is_empty() {
            let _ = fs::remove_file(path);
            return;
        }
        if let Some(parent) = path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        if let Ok(data) = serde_json::to_string(&self.operations) {
            let tmp = path.with_extension("json.tmp");
            if fs::write(&tmp, data).is_ok() {
                let _ = fs::rename(&tmp, path);
            }
        }
    }

    pub fn prepare(
        &mut self,
        source: PathBuf,
        primary_destination: PathBuf,
        copied_destinations: Vec<PathBuf>,
        obsolete_locations: Vec<PathBuf>,
        desired_destinations: Vec<PathBuf>,
        content_hash: Option<String>,
    ) -> String {
        let op_id = uuid::Uuid::new_v4().simple().to_string();
        self.operations.push(FilesystemOperation {
            operation_id: op_id.clone(),
            source: Some(source),
            primary_destination: Some(primary_destination),
            copied_destinations,
            obsolete_locations,
            desired_destinations,
            content_hash,
            completed: false,
            operation_type: "allocation".to_string(),
            intermediate_path: None,
        });
        self.persist();
        op_id
    }

    pub fn update(
        &mut self,
        op_id: &str,
        copied_destinations: Vec<PathBuf>,
        primary_destination: Option<PathBuf>,
        desired_destinations: Option<Vec<PathBuf>>,
    ) {
        if let Some(op) = self.operations.iter_mut().find(|o| o.operation_id == op_id) {
            op.copied_destinations = copied_destinations;
            if let Some(p) = primary_destination {
                op.primary_destination = Some(p);
            }
            if let Some(d) = desired_destinations {
                op.desired_destinations = d;
            }
            self.persist();
        }
    }

    pub fn complete(&mut self, operation_ids: &[String]) {
        let wanted: HashSet<String> = if operation_ids.is_empty() {
            self.operations.iter().map(|o| o.operation_id.clone()).collect()
        } else {
            operation_ids.iter().cloned().collect()
        };
        let output_dir = self
            .journal_path
            .as_ref()
            .and_then(|p| p.parent())
            .map(Path::to_path_buf);

        let mut remaining = Vec::new();
        for op in self.operations.drain(..) {
            if !wanted.contains(&op.operation_id) {
                remaining.push(op);
                continue;
            }
            if !Self::remove_obsolete(&op, output_dir.as_deref()) {
                remaining.push(op);
            }
        }
        self.operations = remaining;
        self.persist();
    }

    fn remove_obsolete(op: &FilesystemOperation, output_dir: Option<&Path>) -> bool {
        if op.obsolete_locations.is_empty() {
            return true;
        }
        if let Some(out) = output_dir {
            if op
                .desired_destinations
                .iter()
                .chain(op.obsolete_locations.iter())
                .any(|p| is_forbidden_path(p, out))
            {
                return false;
            }
        }
        let Some(ref expected_hash) = op.content_hash else {
            return false;
        };
        if op.desired_destinations.is_empty() {
            return false;
        }
        for dest in &op.desired_destinations {
            if !dest.is_file() {
                return false;
            }
            if sha256_file(dest).ok().as_deref() != Some(expected_hash.as_str()) {
                return false;
            }
        }
        let desired_keys: HashSet<PathBuf> =
            op.desired_destinations.iter().map(normalized_path).collect();
        for obs in &op.obsolete_locations {
            if desired_keys.contains(&normalized_path(obs)) {
                continue;
            }
            if obs.is_file() && sha256_file(obs).ok().as_deref() == Some(expected_hash.as_str()) {
                let _ = fs::remove_file(obs);
            }
        }
        true
    }

    pub fn rollback(&mut self) {
        let output_dir = self
            .journal_path
            .as_ref()
            .and_then(|p| p.parent())
            .map(Path::to_path_buf);
        for op in self.operations.drain(..).rev() {
            for copied in &op.copied_destinations {
                if let Some(ref out) = output_dir {
                    if is_forbidden_path(copied, out) {
                        continue;
                    }
                }
                let _ = fs::remove_file(copied);
            }
            if let (Some(src), Some(dst)) = (&op.source, &op.primary_destination) {
                if dst.is_file() && !src.exists() {
                    let _ = move_file_cross_fs(dst, src);
                }
            }
        }
        self.persist();
    }
}

#[derive(Clone, Debug)]
pub struct DesiredLocation {
    pub role: String,
    pub directory: PathBuf,
    pub person_id: Option<i64>,
}

#[allow(dead_code)]
#[derive(Clone, Debug)]
pub struct AllocationResult {
    pub photo_id: i64,
    pub primary_destination: Option<PathBuf>,
    pub copied_destinations: Vec<PathBuf>,
    pub unknown: bool,
    pub error: Option<String>,
    pub operation_id: Option<String>,
}

pub struct StagingAllocationService<'a> {
    conn: &'a Connection,
    output_dir: PathBuf,
    pub journal: FilesystemOperationJournal,
}

impl<'a> StagingAllocationService<'a> {
    pub fn new(conn: &'a Connection, output_dir: Option<PathBuf>) -> Self {
        let out = output_dir.unwrap_or_else(|| ConfigStore::new(conn).output_dir());
        let journal = FilesystemOperationJournal::new(Some(
            out.join(".facevault-allocation-journal.json"),
        ));
        Self {
            conn,
            output_dir: out,
            journal,
        }
    }

    pub fn desired_locations(
        &self,
        photo_id: i64,
        additional_person_ids: &[i64],
    ) -> ApiResult<Vec<DesiredLocation>> {
        let mut person_ids: HashSet<i64> = additional_person_ids.iter().copied().collect();

        {
            let mut stmt = self.conn.prepare(
                "SELECT DISTINCT s.person_id
                 FROM subclusters s
                 JOIN subcluster_members sm ON sm.subcluster_id = s.subcluster_id
                 JOIN faces f ON f.face_id = sm.face_id
                 WHERE f.photo_id = ?1 AND s.status = 'active' AND s.person_id IS NOT NULL",
            )?;
            for row in stmt.query_map(params![photo_id], |r| r.get::<_, i64>(0))? {
                person_ids.insert(row?);
            }
        }
        {
            let mut stmt = self.conn.prepare(
                "SELECT DISTINCT person_id FROM photo_identity_assignments WHERE photo_id = ?1",
            )?;
            for row in stmt.query_map(params![photo_id], |r| r.get::<_, i64>(0))? {
                person_ids.insert(row?);
            }
        }

        let mut active_people: Vec<(i64, String)> = Vec::new();
        {
            let mut stmt = self.conn.prepare(
                "SELECT person_id, COALESCE(display_name, '') FROM persons WHERE status = 'active' ORDER BY person_id",
            )?;
            for row in stmt.query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)))? {
                active_people.push(row?);
            }
        }

        let matched_people: Vec<(i64, String)> = active_people
            .iter()
            .filter(|(pid, _)| person_ids.contains(pid))
            .cloned()
            .collect();

        if !matched_people.is_empty() {
            let mut out = Vec::new();
            for (idx, (pid, name)) in matched_people.into_iter().enumerate() {
                let others: Vec<String> = active_people
                    .iter()
                    .filter(|(opid, _)| *opid != pid)
                    .map(|(_, oname)| oname.clone())
                    .collect();
                let safe_name = validate_person_directory_name(Some(&name), &others)?;
                out.push(DesiredLocation {
                    role: if idx == 0 {
                        "canonical".to_string()
                    } else {
                        "person_copy".to_string()
                    },
                    directory: self.output_dir.join(safe_name),
                    person_id: Some(pid),
                });
            }
            return Ok(out);
        }

        let has_face: bool = self
            .conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM faces WHERE photo_id = ?1)",
                params![photo_id],
                |r| r.get(0),
            )
            .unwrap_or(false);
        let sys_dir = if has_face { "Unknown" } else { "No_Face" };
        Ok(vec![DesiredLocation {
            role: "canonical".to_string(),
            directory: self.output_dir.join(sys_dir),
            person_id: None,
        }])
    }

    pub fn allocate_photo(
        &mut self,
        photo_id: i64,
        additional_person_ids: &[i64],
    ) -> AllocationResult {
        let photo_row: Option<(String, String, Option<String>)> = self
            .conn
            .query_row(
                "SELECT file_path, file_hash, import_batch_id FROM photos WHERE photo_id = ?1",
                params![photo_id],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .optional()
            .ok()
            .flatten();

        let Some((mut file_path, file_hash, batch_id)) = photo_row else {
            return AllocationResult {
                photo_id,
                primary_destination: None,
                copied_destinations: Vec::new(),
                unknown: false,
                error: Some("photo_not_found".to_string()),
                operation_id: None,
            };
        };

        // Check unresolved staging source resolution if file missing
        let unresolved_sid: Option<i64> = self
            .conn
            .query_row(
                "SELECT staging_id FROM staging_items WHERE photo_id = ?1 AND resolved_at IS NULL ORDER BY staging_id LIMIT 1",
                params![photo_id],
                |r| r.get(0),
            )
            .optional()
            .ok()
            .flatten();
        if let Some(sid) = unresolved_sid {
            let media = StagingMediaService::new(self.conn);
            let res = media.resolve_source(sid);
            match res.path {
                Some(p) => {
                    file_path = p.to_string_lossy().into_owned();
                    let _ = self.conn.execute(
                        "UPDATE photos SET file_path = ?1 WHERE photo_id = ?2",
                        params![file_path, photo_id],
                    );
                }
                None => {
                    return AllocationResult {
                        photo_id,
                        primary_destination: None,
                        copied_destinations: Vec::new(),
                        unknown: false,
                        error: Some("source_missing".to_string()),
                        operation_id: None,
                    };
                }
            }
        }

        let desired = match self.desired_locations(photo_id, additional_person_ids) {
            Ok(d) if !d.is_empty() => d,
            Ok(_) => {
                return AllocationResult {
                    photo_id,
                    primary_destination: None,
                    copied_destinations: Vec::new(),
                    unknown: false,
                    error: Some("desired_locations_required".to_string()),
                    operation_id: None,
                };
            }
            Err(e) => {
                return AllocationResult {
                    photo_id,
                    primary_destination: None,
                    copied_destinations: Vec::new(),
                    unknown: false,
                    error: Some(e.to_string()),
                    operation_id: None,
                };
            }
        };

        let source = PathBuf::from(&file_path);
        let existing_rows: Vec<(i64, String, String, Option<i64>, String)> = {
            let mut acc = Vec::new();
            if let Ok(mut stmt) = self.conn.prepare(
                "SELECT location_id, path, role, person_id, content_hash FROM photo_locations WHERE photo_id = ?1",
            ) {
                if let Ok(rows) = stmt.query_map(params![photo_id], |r| {
                    Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?))
                }) {
                    for row in rows.flatten() {
                        acc.push(row);
                    }
                }
            }
            acc
        };

        if is_forbidden_path(&source, &self.output_dir)
            || desired
                .iter()
                .any(|d| is_forbidden_path(&d.directory, &self.output_dir))
            || existing_rows
                .iter()
                .any(|(_, p, _, _, _)| is_forbidden_path(p, &self.output_dir))
        {
            return AllocationResult {
                photo_id,
                primary_destination: None,
                copied_destinations: Vec::new(),
                unknown: false,
                error: Some("forbidden_path".to_string()),
                operation_id: None,
            };
        }

        if !source.is_file() {
            return AllocationResult {
                photo_id,
                primary_destination: None,
                copied_destinations: Vec::new(),
                unknown: false,
                error: Some("source_missing".to_string()),
                operation_id: None,
            };
        }

        let physical_hash = match sha256_file(&source) {
            Ok(h) => h,
            Err(e) => {
                return AllocationResult {
                    photo_id,
                    primary_destination: None,
                    copied_destinations: Vec::new(),
                    unknown: false,
                    error: Some(e.to_string()),
                    operation_id: None,
                };
            }
        };

        let mut canonical_idx = desired
            .iter()
            .position(|d| d.role == "canonical")
            .unwrap_or(0);
        for (idx, loc) in desired.iter().enumerate() {
            let candidate = existing_rows
                .iter()
                .find(|(_, _, _, pid, _)| *pid == loc.person_id)
                .map(|(_, p, _, _, _)| PathBuf::from(p))
                .unwrap_or_else(|| source.clone());
            if candidate.parent().map(normalized_path) == Some(normalized_path(&loc.directory))
                && same_hash(&candidate, &physical_hash)
            {
                canonical_idx = idx;
                break;
            }
        }

        let mut ordered = vec![desired[canonical_idx].clone()];
        for (idx, loc) in desired.into_iter().enumerate() {
            if idx != canonical_idx {
                ordered.push(loc);
            }
        }

        let filename = source
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("photo.jpg");

        let mut planned: Vec<(DesiredLocation, PathBuf)> = Vec::new();
        for loc in &ordered {
            let existing_path = existing_rows
                .iter()
                .find(|(_, _, _, pid, _)| *pid == loc.person_id)
                .map(|(_, p, _, _, _)| PathBuf::from(p));
            let dest = destination_path(
                filename,
                &loc.directory,
                &physical_hash,
                existing_path.as_deref(),
            );
            if is_forbidden_path(&dest, &self.output_dir) {
                return AllocationResult {
                    photo_id,
                    primary_destination: None,
                    copied_destinations: Vec::new(),
                    unknown: false,
                    error: Some("forbidden_path".to_string()),
                    operation_id: None,
                };
            }
            planned.push((loc.clone(), dest));
        }

        let mut desired_paths: Vec<PathBuf> = planned.iter().map(|(_, p)| p.clone()).collect();
        let desired_keys: HashSet<PathBuf> = desired_paths.iter().map(normalized_path).collect();
        let mut obsolete: Vec<PathBuf> = existing_rows
            .iter()
            .map(|(_, p, _, _, _)| PathBuf::from(p))
            .filter(|p| !desired_keys.contains(&normalized_path(p)))
            .collect();
        if !desired_keys.contains(&normalized_path(&source))
            && same_hash(&desired_paths[0], &physical_hash)
        {
            obsolete.push(source.clone());
        }

        let op_id = self.journal.prepare(
            source.clone(),
            desired_paths[0].clone(),
            Vec::new(),
            obsolete,
            desired_paths.clone(),
            Some(physical_hash.clone()),
        );

        let primary = if same_hash(&desired_paths[0], &physical_hash) {
            desired_paths[0].clone()
        } else {
            let dest = destination_path(filename, &ordered[0].directory, &physical_hash, None);
            if let Err(err) = move_file_cross_fs(&source, &dest) {
                return AllocationResult {
                    photo_id,
                    primary_destination: None,
                    copied_destinations: Vec::new(),
                    unknown: false,
                    error: Some(err.to_string()),
                    operation_id: Some(op_id),
                };
            }
            let _ = add_event_log(
                self.conn,
                "photo_moved",
                "system",
                "photo",
                photo_id,
                &json!({"reason": "scan_move"}),
                Some(&json!({"file_path": source.to_string_lossy()})),
                Some(&json!({"file_path": dest.to_string_lossy()})),
                batch_id.as_deref(),
            );
            desired_paths[0] = dest.clone();
            self.journal
                .update(&op_id, Vec::new(), Some(dest.clone()), Some(desired_paths.clone()));
            dest
        };

        let mut copied_destinations = Vec::new();
        let mut created_copies = Vec::new();
        let primary_name = primary
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or(filename);

        for idx in 1..planned.len() {
            let planned_path = &planned[idx].1;
            let loc = &planned[idx].0;
            if same_hash(planned_path, &physical_hash) {
                desired_paths[idx] = planned_path.clone();
                copied_destinations.push(planned_path.clone());
            } else {
                let copy_dest = destination_path(primary_name, &loc.directory, &physical_hash, None);
                if same_hash(&copy_dest, &physical_hash) {
                    desired_paths[idx] = copy_dest.clone();
                    copied_destinations.push(copy_dest);
                    continue;
                }
                desired_paths[idx] = copy_dest.clone();
                let mut next_created = created_copies.clone();
                next_created.push(copy_dest.clone());
                self.journal.update(
                    &op_id,
                    next_created,
                    Some(primary.clone()),
                    Some(desired_paths.clone()),
                );
                if let Some(parent) = copy_dest.parent() {
                    if let Err(err) = fs::create_dir_all(parent) {
                        return AllocationResult {
                            photo_id,
                            primary_destination: Some(primary),
                            copied_destinations,
                            unknown: false,
                            error: Some(err.to_string()),
                            operation_id: Some(op_id),
                        };
                    }
                }
                if let Err(err) = fs::copy(&primary, &copy_dest) {
                    return AllocationResult {
                        photo_id,
                        primary_destination: Some(primary),
                        copied_destinations,
                        unknown: false,
                        error: Some(err.to_string()),
                        operation_id: Some(op_id),
                    };
                }
                created_copies.push(copy_dest.clone());
                copied_destinations.push(copy_dest);
            }
        }

        // Reconcile photo_locations rows & update photos.file_path
        let now = utc_now_str();
        let _ = self
            .conn
            .execute("DELETE FROM photo_locations WHERE photo_id = ?1", params![photo_id]);
        for (idx, (loc, _)) in planned.iter().enumerate() {
            let p = &desired_paths[idx];
            let role = if normalized_path(p) == normalized_path(&primary) {
                "canonical"
            } else {
                "person_copy"
            };
            let _ = self.conn.execute(
                "INSERT OR REPLACE INTO photo_locations (photo_id, path, role, person_id, content_hash, created_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
                params![
                    photo_id,
                    p.to_string_lossy().as_ref(),
                    role,
                    loc.person_id,
                    file_hash,
                    now
                ],
            );
        }

        let _ = self.conn.execute(
            "UPDATE photos SET file_path = ?1 WHERE photo_id = ?2",
            params![primary.to_string_lossy().as_ref(), photo_id],
        );
        let _ = add_event_log(
            self.conn,
            "photo_organized",
            "system",
            "photo",
            photo_id,
            &json!({"reason": "scan_organization"}),
            None,
            Some(&json!({
                "file_path": primary.to_string_lossy(),
                "person_id": ordered[0].person_id,
                "action": "allocated",
                "operation_id": op_id,
            })),
            batch_id.as_deref(),
        );
        self.journal.update(
            &op_id,
            created_copies,
            Some(primary.clone()),
            Some(desired_paths),
        );

        AllocationResult {
            photo_id,
            primary_destination: Some(primary),
            copied_destinations,
            unknown: ordered[0].person_id.is_none(),
            error: None,
            operation_id: Some(op_id),
        }
    }

    pub fn allocate_group(&mut self, subcluster_id: i64, person_id: i64) -> Vec<AllocationResult> {
        let mut photo_ids = Vec::new();
        if let Ok(mut stmt) = self.conn.prepare(
            "SELECT DISTINCT f.photo_id
             FROM faces f
             JOIN subcluster_members sm ON sm.face_id = f.face_id
             WHERE sm.subcluster_id = ?1 AND f.photo_id IS NOT NULL
             ORDER BY f.photo_id",
        ) {
            if let Ok(rows) = stmt.query_map(params![subcluster_id], |r| r.get::<_, i64>(0)) {
                for pid in rows.flatten() {
                    photo_ids.push(pid);
                }
            }
        }
        photo_ids
            .into_iter()
            .map(|pid| self.allocate_photo(pid, &[person_id]))
            .collect()
    }

    #[allow(dead_code)]
    pub fn complete_allocations(&mut self, results: &[AllocationResult]) {
        let ids: Vec<String> = results
            .iter()
            .filter_map(|r| r.operation_id.clone())
            .collect();
        if !ids.is_empty() {
            self.journal.complete(&ids);
        }
    }

    #[allow(dead_code)]
    pub fn rollback_allocations(&mut self) {
        self.journal.rollback();
    }

    pub fn into_journal(self) -> FilesystemOperationJournal {
        self.journal
    }
}

fn same_hash(path: &Path, expected_hash: &str) -> bool {
    path.is_file() && sha256_file(path).ok().as_deref() == Some(expected_hash)
}

fn destination_path(
    filename: &str,
    directory: &Path,
    content_hash: &str,
    existing: Option<&Path>,
) -> PathBuf {
    if let Some(ex) = existing {
        if ex.parent().map(normalized_path) == Some(normalized_path(directory))
            && same_hash(ex, content_hash)
        {
            return ex.to_path_buf();
        }
    }
    let src_path = Path::new(filename);
    let stem = src_path.file_stem().and_then(|s| s.to_str()).unwrap_or("file");
    let ext = src_path.extension().and_then(|s| s.to_str()).unwrap_or("");
    let mut dest = directory.join(filename);
    let mut counter = 1usize;
    while dest.exists() && !same_hash(&dest, content_hash) {
        let candidate = if ext.is_empty() {
            format!("{stem}_{counter}")
        } else {
            format!("{stem}_{counter}.{ext}")
        };
        dest = directory.join(candidate);
        counter += 1;
    }
    dest
}

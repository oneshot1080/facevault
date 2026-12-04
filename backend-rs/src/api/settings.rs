#![allow(unused_imports)]

use super::*;
use super::events::format_hhmm;

impl BackendApi {
    pub fn get_config(&self) -> ApiResult<Value> {
        let conn = self.db.open()?;
        let cfg = ConfigStore::new(&conn);
        let mut settings = Map::new();
        for key in ["output_dir", "threshold_preset", "gpu_backend", "scan_depth"] {
            if let Some(val) = cfg.get(key) {
                if !val.is_empty() {
                    settings.insert(key.to_string(), Value::String(val));
                }
            }
        }
        Ok(json!({ "settings": Value::Object(settings) }))
    }

    pub fn update_config(&self, settings: HashMap<String, String>) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;
        let cfg = ConfigStore::new(&tx);

        let mut validated = HashMap::new();
        for (k, v) in &settings {
            validated.insert(k.clone(), validate_setting(k, v)?);
        }

        let watched_str = validated
            .get("watched_folders")
            .cloned()
            .or_else(|| cfg.get("watched_folders"))
            .unwrap_or_default();
        let excluded_str = validated
            .get("exclude_folders")
            .cloned()
            .or_else(|| cfg.get("exclude_folders"))
            .unwrap_or_default();
        let output_str = validated
            .get("output_dir")
            .cloned()
            .or_else(|| cfg.get("output_dir"))
            .unwrap_or_default();

        let watched: Vec<String> = watched_str.split(',').map(String::from).collect();
        let excluded: Vec<String> = excluded_str.split(',').map(String::from).collect();
        validate_folder_sets(&watched, &excluded, Some(&output_str))?;

        let mut before = Map::new();
        let mut after = Map::new();
        let mut keys: Vec<String> = validated.keys().cloned().collect();
        keys.sort();
        for k in &keys {
            before.insert(
                k.clone(),
                cfg.get(k).map(Value::String).unwrap_or(Value::Null),
            );
        }
        for (k, v) in &validated {
            cfg.set(k, v)?;
        }
        for k in &keys {
            after.insert(k.clone(), Value::String(cfg.get(k).unwrap_or_default()));
        }

        add_event_log(
            &tx,
            "config_changed",
            "user",
            "config",
            0,
            &json!({ "reason": "user_config_update", "keys": keys }),
            Some(&Value::Object(before)),
            Some(&Value::Object(after.clone())),
            None,
        )?;
        tx.commit()?;

        if validated.contains_key("gpu_backend") || validated.contains_key("gpu_device_id") {
            self.engine_cache.invalidate();
        }
        Ok(json!({ "settings": Value::Object(after) }))
    }

    pub fn get_dashboard(&self) -> ApiResult<Value> {
        let conn = self.db.open()?;
        let total_photos: i64 = conn.query_row("SELECT COUNT(*) FROM photos", [], |r| r.get(0))?;
        let active_persons: i64 = conn.query_row(
            "SELECT COUNT(*) FROM persons
             WHERE COALESCE(status, '') != 'deleted'
               AND COALESCE(display_name, '') NOT IN ('DoNot_Scan', 'Others', 'donot_scan', 'others')",
            [],
            |r| r.get(0),
        )?;
        let corrupt_photos: i64 = conn.query_row(
            "SELECT COUNT(*) FROM photos WHERE status = 'corrupt'",
            [],
            |r| r.get(0),
        )?;
        let staging_count: i64 = conn.query_row(
            "SELECT COUNT(*) FROM staging_items WHERE resolution IS NULL",
            [],
            |r| r.get(0),
        )?;

        let today_start = Utc::now().format("%Y-%m-%d 00:00:00").to_string();
        let moved_today: i64 = conn.query_row(
            "SELECT COUNT(*) FROM event_log
             WHERE ts >= ?1 AND event_type IN ('photo_moved', 'photo_organized')",
            params![today_start],
            |r| r.get(0),
        )?;

        let mut recent = Vec::new();
        {
            let mut stmt = conn.prepare(
                "SELECT ts, event_type, COALESCE(actor, '') FROM event_log ORDER BY ts DESC, event_id DESC LIMIT 10",
            )?;
            let rows = stmt.query_map([], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                ))
            })?;
            for row in rows.flatten() {
                let hhmm = format_hhmm(&row.0);
                recent.push(format!("[{hhmm}] {}: {}", row.1, row.2));
            }
        }

        let db_size_str = match fs::metadata(self.db.path()) {
            Ok(meta) => format!("{:.2} MB", meta.len() as f64 / (1024.0 * 1024.0)),
            Err(_) => "0 MB".to_string(),
        };

        Ok(json!({
            "totalPhotos": total_photos,
            "activePersons": active_persons,
            "stagingItemsCount": staging_count,
            "corruptPhotos": corrupt_photos,
            "dbSizeBytes": db_size_str,
            "recentLogsSummary": recent,
            "movedToday": moved_today,
        }))
    }

    pub fn get_folders(&self) -> ApiResult<Value> {
        let conn = self.db.open()?;
        let cfg = ConfigStore::new(&conn);
        let watched: Vec<String> = cfg
            .get("watched_folders")
            .unwrap_or_default()
            .split(',')
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect();
        let excluded: Vec<String> = cfg
            .get("exclude_folders")
            .unwrap_or_default()
            .split(',')
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect();
        Ok(json!({
            "watchedFolders": watched,
            "excludeFolders": excluded,
        }))
    }

    pub fn update_folders(
        &self,
        watched_folders: Vec<String>,
        exclude_folders: Vec<String>,
    ) -> ApiResult<Value> {
        let mut conn = self.db.open()?;
        let tx = conn.transaction()?;
        let cfg = ConfigStore::new(&tx);
        let output_dir = cfg.output_dir().to_string_lossy().into_owned();
        validate_folder_sets(&watched_folders, &exclude_folders, Some(&output_dir))?;
        let watched_val = validate_setting("watched_folders", &watched_folders.join(","))?;
        let excluded_val = validate_setting("exclude_folders", &exclude_folders.join(","))?;
        cfg.set("watched_folders", &watched_val)?;
        cfg.set("exclude_folders", &excluded_val)?;
        tx.commit()?;
        Ok(json!({
            "success": true,
            "message": "Folders updated successfully.",
        }))
    }

}
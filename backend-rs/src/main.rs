mod api;
mod config;
mod core_services;
mod db;
mod engine;
mod error;
mod http;
mod library_paths;
mod lock;
mod math;
mod organizer;
mod staging_media;

#[cfg(test)]
mod integration_tests;

pub mod logging {
    use std::fs::{File, OpenOptions};
    use std::io::Write;
    use std::path::Path;
    use std::sync::{Mutex, OnceLock};

    use chrono::Utc;

    static LOG_FILE: OnceLock<Mutex<File>> = OnceLock::new();

    pub fn init(log_path: &Path) {
        if let Some(parent) = log_path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        if let Ok(file) = OpenOptions::new().create(true).append(true).open(log_path) {
            let _ = LOG_FILE.set(Mutex::new(file));
        }
    }

    fn write_line(level: &str, msg: &str) {
        if let Some(mtx) = LOG_FILE.get() {
            if let Ok(mut file) = mtx.lock() {
                let ts = Utc::now().format("%Y-%m-%d %H:%M:%S");
                let _ = writeln!(file, "{ts} [{level}] {msg}");
            }
        }
    }

    pub fn log_info(msg: &str) {
        write_line("INFO", msg);
    }

    pub fn log_error(msg: &str) {
        write_line("ERROR", msg);
    }
}

use std::io::Write;
use std::path::PathBuf;
use std::sync::Arc;

use clap::{Parser, Subcommand};
use serde_json::json;

use crate::api::BackendApi;
use crate::config::default_db_path;
use crate::db::Database;
use crate::http::start_http_server;
use crate::lock::BackendInstanceLock;

#[derive(Parser)]
#[command(name = "facevault-backend", version, about = "FaceVault native Rust backend")]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// Start the authenticated loopback HTTP server on 127.0.0.1:0.
    RunHttp {
        #[arg(long = "launch-token", env = "FACEVAULT_LAUNCH_TOKEN")]
        launch_token: String,
        #[arg(long = "parent-pid", env = "FACEVAULT_PARENT_PID")]
        parent_pid: i32,
        #[arg(long = "db-path", env = "FACEVAULT_DB_PATH")]
        db_path: Option<PathBuf>,
    },
    /// Import pre-sorted person directories from output_dir and extract face embeddings.
    SyncLibrary {
        #[arg(long = "db-path", env = "FACEVAULT_DB_PATH")]
        db_path: Option<PathBuf>,
        #[arg(long = "max-samples", default_value_t = 16)]
        max_samples: usize,
    },
    /// Auto-classify staging items against known persons and merge duplicate unidentified groups.
    AutoClassify {
        #[arg(long = "db-path", env = "FACEVAULT_DB_PATH")]
        db_path: Option<PathBuf>,
    },
}

#[tokio::main]
async fn main() {
    let cli = Cli::parse();
    match cli.command {
        Commands::RunHttp {
            launch_token,
            parent_pid,
            db_path,
        } => {
            if launch_token.trim().is_empty() {
                eprintln!("--launch-token must be nonempty");
                std::process::exit(2);
            }
            if parent_pid < 1 {
                eprintln!("--parent-pid must be >= 1");
                std::process::exit(2);
            }
            let resolved_db = db_path.unwrap_or_else(default_db_path);
            let log_dir = resolved_db
                .parent()
                .map(PathBuf::from)
                .unwrap_or_else(|| config::home_dir().join(".facevault"));
            logging::init(&log_dir.join("facevault.log"));

            let lock_path = log_dir.join("backend.lock");
            let _lock = match BackendInstanceLock::acquire(Some(lock_path.as_path())) {
                Ok(l) if l.acquired => l,
                Ok(_) => {
                    logging::log_info("FaceVault backend is already running; skipping duplicate launch");
                    return;
                }
                Err(err) => {
                    eprintln!("{err}");
                    std::process::exit(1);
                }
            };

            let database = Database::new(resolved_db);
            if let Err(err) = database.init() {
                logging::log_error(&format!("Database initialization failed: {err}"));
                eprintln!("Database initialization failed: {err}");
                std::process::exit(1);
            }

            let api = Arc::new(BackendApi::new(database));
            let running = match start_http_server(api.clone(), launch_token, parent_pid).await {
                Ok(r) => r,
                Err(err) => {
                    logging::log_error(&format!("HTTP server startup failed: {err}"));
                    eprintln!("HTTP server startup failed: {err}");
                    std::process::exit(1);
                }
            };

            // Emit readiness line immediately and flush stdout
            let ready = json!({ "status": "ready", "port": running.port });
            let mut stdout = std::io::stdout().lock();
            let _ = writeln!(stdout, "{ready}");
            let _ = stdout.flush();
            drop(stdout);

            // Wait for graceful shutdown (from /backend/shutdown, parent exit, or SIGINT/SIGTERM)
            let notify_sig = running.shutdown_notify.clone();
            let api_sig = api.clone();
            tokio::spawn(async move {
                let mut sigterm =
                    tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()).ok();
                tokio::select! {
                    _ = tokio::signal::ctrl_c() => {},
                    _ = async {
                        if let Some(ref mut s) = sigterm {
                            s.recv().await;
                        } else {
                            std::future::pending::<()>().await;
                        }
                    } => {},
                }
                let _ = tokio::task::spawn_blocking(move || {
                    api_sig.shutdown(std::time::Duration::from_secs(2));
                })
                .await;
                notify_sig.notify_waiters();
            });

            let _ = running.server_task.await;
        }
        Commands::SyncLibrary {
            db_path,
            max_samples,
        } => {
            let resolved_db = db_path.unwrap_or_else(default_db_path);
            let log_dir = resolved_db
                .parent()
                .map(PathBuf::from)
                .unwrap_or_else(|| config::home_dir().join(".facevault"));
            logging::init(&log_dir.join("facevault.log"));
            let database = Database::new(resolved_db);
            if let Err(err) = database.init() {
                eprintln!("Database initialization failed: {err}");
                std::process::exit(1);
            }
            let api = BackendApi::new(database);
            match api.sync_library_embeddings(max_samples) {
                Ok(res) => println!("{res}"),
                Err(err) => {
                    eprintln!("Sync library failed: {err}");
                    std::process::exit(1);
                }
            }
        }
        Commands::AutoClassify { db_path } => {
            let resolved_db = db_path.unwrap_or_else(default_db_path);
            let log_dir = resolved_db
                .parent()
                .map(PathBuf::from)
                .unwrap_or_else(|| config::home_dir().join(".facevault"));
            logging::init(&log_dir.join("facevault.log"));
            let database = Database::new(resolved_db);
            if let Err(err) = database.init() {
                eprintln!("Database initialization failed: {err}");
                std::process::exit(1);
            }
            let api = BackendApi::new(database);
            match api.auto_classify_staging() {
                Ok(res) => println!("{res}"),
                Err(err) => {
                    eprintln!("Auto-classify failed: {err}");
                    std::process::exit(1);
                }
            }
        }
    }
}

use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::os::unix::fs::OpenOptionsExt;
use std::os::unix::io::AsRawFd;
use std::path::{Path, PathBuf};

pub fn default_lock_path() -> PathBuf {
    crate::config::home_dir().join(".facevault").join("backend.lock")
}

/// POSIX single-instance file lock backed by `flock(LOCK_EX | LOCK_NB)`.
pub struct BackendInstanceLock {
    pub acquired: bool,
    file: Option<File>,
}

impl BackendInstanceLock {
    pub fn acquire(lock_path: Option<&Path>) -> std::io::Result<Self> {
        let path = lock_path
            .map(Path::to_path_buf)
            .unwrap_or_else(default_lock_path);
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let mut file = OpenOptions::new()
            .create(true)
            .read(true)
            .write(true)
            .mode(0o600)
            .open(&path)?;

        let rc = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if rc != 0 {
            let err = std::io::Error::last_os_error();
            if err.raw_os_error() == Some(libc::EWOULDBLOCK)
                || err.raw_os_error() == Some(libc::EAGAIN)
            {
                return Ok(Self {
                    acquired: false,
                    file: None,
                });
            }
            return Err(err);
        }

        let _ = file.set_len(0);
        let _ = writeln!(file, "{}", std::process::id());
        let _ = file.flush();

        Ok(Self {
            acquired: true,
            file: Some(file),
        })
    }

    pub fn release(&mut self) {
        if let Some(file) = self.file.take() {
            if self.acquired {
                unsafe {
                    libc::flock(file.as_raw_fd(), libc::LOCK_UN);
                }
            }
            drop(file);
        }
        self.acquired = false;
    }
}

impl Drop for BackendInstanceLock {
    fn drop(&mut self) {
        self.release();
    }
}

/// Return whether a Linux PID exists and is not a zombie.
pub fn pid_exists(pid: u32) -> bool {
    if pid == 0 {
        return false;
    }
    let rc = unsafe { libc::kill(pid as libc::pid_t, 0) };
    if rc != 0 {
        let err = std::io::Error::last_os_error();
        if err.raw_os_error() == Some(libc::ESRCH) {
            return false;
        }
        // EPERM means process exists but owned by another user.
        if err.raw_os_error() != Some(libc::EPERM) {
            return false;
        }
    }
    if let Ok(stat) = fs::read_to_string(format!("/proc/{pid}/stat")) {
        if let Some(idx) = stat.rfind(')') {
            if let Some(state_byte) = stat.as_bytes().get(idx + 2) {
                if *state_byte == b'Z' {
                    return false;
                }
            }
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn flock_blocks_duplicate_and_releases_cleanly() {
        let dir = tempdir().unwrap();
        let path = dir.path().join("backend.lock");
        let mut first = BackendInstanceLock::acquire(Some(&path)).unwrap();
        assert!(first.acquired);

        let second = BackendInstanceLock::acquire(Some(&path)).unwrap();
        assert!(!second.acquired);

        first.release();
        let third = BackendInstanceLock::acquire(Some(&path)).unwrap();
        assert!(third.acquired);
    }

    #[test]
    fn pid_exists_handles_self_and_dead_pid() {
        assert!(pid_exists(std::process::id()));
        assert!(!pid_exists(999_999_999));
        assert!(!pid_exists(0));
    }
}

"""Backend process spawning, runtime resolution, and lifecycle management on Linux."""
from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import queue
import secrets
import subprocess
import sys
import threading
import time

from facevault_ui.services.http_client import HttpBackendClient
from facevault_ui.services.policies import BackendLifecyclePolicy, BackendRestartPolicy

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BackendRuntime:
    executable: str
    working_directory: str
    is_packaged: bool


class BackendRuntimeResolution:
    @staticmethod
    def resolve(start_directory: str | Path, python_override: str | None = None) -> BackendRuntime:
        env_packaged = os.environ.get("FACEVAULT_PACKAGED_BACKEND", "").strip()
        if env_packaged and os.access(env_packaged, os.X_OK):
            exe = Path(env_packaged).resolve()
            return BackendRuntime(str(exe), str(exe.parent), is_packaged=True)

        base_dir = Path(start_directory).resolve()
        for candidate_dir in (base_dir / "backend", base_dir.parent / "backend"):
            packaged_exe = candidate_dir / "facevault-backend"
            if packaged_exe.is_file() and os.access(packaged_exe, os.X_OK):
                return BackendRuntime(str(packaged_exe), str(candidate_dir), is_packaged=True)

        use_python_only = os.environ.get("FACEVAULT_USE_PYTHON_BACKEND", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        if not python_override and not use_python_only:
            rust_exe = BackendRuntimeResolution._find_rust_binary(base_dir)
            if rust_exe is not None:
                # Run with repo root as working directory so models & libs resolve cleanly
                repo_root = rust_exe.parents[3] if len(rust_exe.parents) > 3 else rust_exe.parent
                return BackendRuntime(str(rust_exe), str(repo_root), is_packaged=True)

        source_backend = BackendRuntimeResolution._find_source_backend(base_dir)
        if source_backend is None:
            raise FileNotFoundError(
                "FaceVault backend was not found beside the app or in this source checkout."
            )

        python_exe = (
            python_override.strip()
            if python_override and python_override.strip()
            else BackendRuntimeResolution.find_default_python(source_backend)
        )
        return BackendRuntime(python_exe, str(source_backend), is_packaged=False)

    @staticmethod
    def find_default_python(source_backend: Path | None = None) -> str:
        # IMPORTANT: Do NOT call .resolve() on a venv python binary because it is a
        # symlink to the base interpreter; resolving it bypasses pyvenv.cfg!
        env_python = os.environ.get("FACEVAULT_PYTHON_PATH", "").strip()
        if env_python and os.access(env_python, os.X_OK):
            return os.path.abspath(env_python)

        candidates: list[Path] = []
        if source_backend is not None:
            candidates.extend([
                source_backend.parent / ".venv" / "bin" / "python",
                source_backend / ".venv" / "bin" / "python",
            ])
        candidates.append(Path.home() / ".facevault" / "venv" / "bin" / "python")

        for candidate in candidates:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return os.path.abspath(str(candidate))

        return sys.executable or "python3"

    @staticmethod
    def _find_rust_binary(start_dir: Path) -> Path | None:
        current = start_dir
        while True:
            for profile in ("release", "debug"):
                candidate = current / "backend-rs" / "target" / profile / "facevault-backend"
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return candidate.resolve()
            if current.parent == current:
                return None
            current = current.parent

    @staticmethod
    def _find_source_backend(start_dir: Path) -> Path | None:
        current = start_dir
        while True:
            backend = current / "backend"
            if (backend / "pyproject.toml").is_file():
                return backend
            if (current / "pyproject.toml").is_file() and (current / "facevault").is_dir():
                return current
            if current.parent == current:
                return None
            current = current.parent


def generate_launch_token() -> str:
    return secrets.token_hex(32)


def parse_readiness_line(line: str | None) -> int | None:
    if not line or not line.strip():
        return None
    try:
        payload = json.loads(line.strip())
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("status") != "ready":
        return None
    port = payload.get("port")
    if isinstance(port, bool) or not isinstance(port, int):
        return None
    if not (1 <= port <= 65535):
        return None
    return port


class BackendManager:
    """Owns the local backend child process and its authenticated HTTP client."""

    def __init__(
        self,
        start_directory: str | Path | None = None,
        python_override: str | None = None,
    ) -> None:
        self._start_dir = Path(start_directory) if start_directory else Path(__file__).resolve().parents[3]
        self._python_override = python_override
        self._process: subprocess.Popen[str] | None = None
        self._client: HttpBackendClient | None = None
        self._restart_policy = BackendRestartPolicy()
        self._lock = threading.Lock()

    @property
    def client(self) -> HttpBackendClient | None:
        return self._client

    def start(self, timeout: float = 60.0) -> HttpBackendClient:
        with self._lock:
            if self._client is not None and self.is_healthy():
                return self._client

            runtime = BackendRuntimeResolution.resolve(self._start_dir, self._python_override)
            token = generate_launch_token()
            env = os.environ.copy()
            env["FACEVAULT_LAUNCH_TOKEN"] = token
            env["FACEVAULT_PARENT_PID"] = str(os.getpid())
            env["PYTHONUNBUFFERED"] = "1"
            if not runtime.is_packaged:
                existing_pp = env.get("PYTHONPATH", "")
                env["PYTHONPATH"] = (
                    f"{runtime.working_directory}:{existing_pp}"
                    if existing_pp
                    else runtime.working_directory
                )

            cmd = (
                [runtime.executable, "run-http"]
                if runtime.is_packaged
                else [runtime.executable, "-m", "facevault.main", "run-http"]
            )
            logger.info("Starting FaceVault backend: %s (cwd=%s)", cmd, runtime.working_directory)

            proc = subprocess.Popen(
                cmd,
                cwd=runtime.working_directory,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            self._process = proc

            stderr_lines: list[str] = []
            ready_queue: queue.Queue[int | Exception] = queue.Queue()

            def _read_stdout() -> None:
                assert proc.stdout is not None
                try:
                    for raw_line in iter(proc.stdout.readline, ""):
                        port = parse_readiness_line(raw_line)
                        if port is not None:
                            ready_queue.put(port)
                            return
                    ready_queue.put(
                        RuntimeError("Backend closed stdout without reporting readiness.")
                    )
                except Exception as exc:
                    ready_queue.put(exc)

            def _drain_stderr() -> None:
                assert proc.stderr is not None
                for raw_line in iter(proc.stderr.readline, ""):
                    stderr_lines.append(raw_line.rstrip())
                    if len(stderr_lines) > 50:
                        stderr_lines.pop(0)

            threading.Thread(target=_read_stdout, name="facevault-backend-stdout", daemon=True).start()
            threading.Thread(target=_drain_stderr, name="facevault-backend-stderr", daemon=True).start()

            try:
                result = ready_queue.get(timeout=timeout)
            except queue.Empty as exc:
                self._terminate_locked()
                raise TimeoutError(
                    f"Timed out waiting for FaceVault backend readiness. Stderr: {' | '.join(stderr_lines[-5:])}"
                ) from exc

            if isinstance(result, Exception):
                self._terminate_locked()
                detail = " | ".join(stderr_lines[-5:])
                raise RuntimeError(f"{result} {detail}".strip()) from result

            client = HttpBackendClient(f"http://127.0.0.1:{result}", token)
            health = client.ping(timeout=5.0)
            if health.status.lower() not in {"ok", "healthy"}:
                client.close()
                self._terminate_locked()
                raise RuntimeError(f"Unexpected backend health status: {health.status}")

            self._client = client
            self._restart_policy.record_heartbeat_success()
            return client

    def is_healthy(self) -> bool:
        if self._client is None:
            return False
        try:
            health = self._client.ping(timeout=3.0)
            ok = health.status.lower() in {"ok", "healthy"}
            if ok:
                self._restart_policy.record_heartbeat_success()
            return ok
        except Exception:
            return False

    def restart_if_allowed(self) -> HttpBackendClient | None:
        if not self._restart_policy.try_acquire_restart():
            return None
        try:
            self.shutdown()
            return self.start()
        except Exception:
            logger.exception("Backend restart failed")
            return None
        finally:
            self._restart_policy.release_restart()

    def shutdown(self) -> None:
        with self._lock:
            client = self._client
            self._client = None
            if client is not None:
                try:
                    client.shutdown(timeout=BackendLifecyclePolicy.SHUTDOWN_GRACE_SECONDS)
                except Exception:
                    pass
                finally:
                    try:
                        client.close()
                    except Exception:
                        pass
            self._terminate_locked()

    def _terminate_locked(self) -> None:
        proc = self._process
        self._process = None
        if proc is None:
            return
        if proc.poll() is not None:
            return
        deadline = time.monotonic() + BackendLifecyclePolicy.SHUTDOWN_GRACE_SECONDS
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return
            time.sleep(0.05)
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass

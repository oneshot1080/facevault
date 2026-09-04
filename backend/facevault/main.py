"""FaceVault CLI entry point."""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

# Add backend directory to path
_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "backend"))

import click

# Configure logging to file (not terminal — TUI needs clean stdout)
_LOG_PATH = Path.home() / ".facevault" / "facevault.log"
_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.FileHandler(_LOG_PATH, encoding="utf-8")],
)
logger = logging.getLogger(__name__)
_CRITICAL_LOG_PATH = Path.home() / ".facevault" / "critical_errors.log"


def _handle_uncaught_exception(exc_type, exc_value, exc_traceback):
    logger.critical("Uncaught FaceVault exception", exc_info=(exc_type, exc_value, exc_traceback))
    try:
        with _CRITICAL_LOG_PATH.open("a", encoding="utf-8") as handle:
            import traceback
            traceback.print_exception(exc_type, exc_value, exc_traceback, file=handle)
    except Exception:
        pass


sys.excepthook = _handle_uncaught_exception


@click.group()
def cli() -> None:
    """FaceVault — Face-recognition photo organiser for Intel Arc A370M."""


@cli.command()
def service() -> None:
    """Run the background watcher service (foreground mode, no Windows Service install)."""
    from facevault.db.database import init_db
    from facevault.service.windows_service import run_foreground

    init_db()
    click.echo("Starting FaceVault watcher in foreground... (Ctrl+C to stop)")
    run_foreground()


@cli.command("install-service")
def install_service() -> None:
    """Install FaceVault as a Windows Service (requires admin + pywin32)."""
    from facevault.service.windows_service import install_service as _install
    _install()


@cli.command("start-service")
def start_service() -> None:
    """Start the installed Windows Service."""
    from facevault.service.windows_service import start_service as _start
    _start()


@cli.command("stop-service")
def stop_service() -> None:
    """Stop the Windows Service."""
    from facevault.service.windows_service import stop_service as _stop
    _stop()


@cli.command("remove-service")
def remove_service() -> None:
    """Uninstall the Windows Service."""
    from facevault.service.windows_service import remove_service as _remove
    _remove()


@cli.command("run-http")
@click.option("--launch-token", envvar="FACEVAULT_LAUNCH_TOKEN", required=True)
@click.option("--parent-pid", envvar="FACEVAULT_PARENT_PID", required=True, type=click.IntRange(min=1))
def run_http(launch_token: str, parent_pid: int) -> None:
    """Start the authenticated loopback server for the desktop frontend."""
    from facevault.db.database import init_db
    from facevault.service.backend_instance import BackendInstanceLock
    from facevault.service.http_server import serve_http

    if not launch_token:
        raise click.UsageError("--launch-token must be nonempty")
    with BackendInstanceLock.acquire() as instance_lock:
        if not instance_lock.acquired:
            logger.info("FaceVault backend is already running; skipping duplicate launch")
            return

        init_db()
        server = serve_http(None, launch_token, parent_pid)
        click.echo(json.dumps({"status": "ready", "port": server.port}, separators=(",", ":")))
        try:
            while not server.wait_closed(timeout=0.25):
                pass
        except KeyboardInterrupt:
            server.shutdown()
        finally:
            runner = getattr(server, "_refinement_scheduler_runner", None)
            if runner is not None:
                runner.stop()
            server.shutdown()
            server.wait_closed(timeout=5)


if __name__ == "__main__":
    cli()

"""FaceVault CLI entry point."""
from __future__ import annotations

import logging
import sys
import time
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


@click.group(invoke_without_command=True)
@click.pass_context
def cli(ctx: click.Context) -> None:
    """FaceVault — Face-recognition photo organiser for Intel Arc A370M."""
    conda_python = r"C:\Users\Admin\miniconda3\envs\gpu_env\python.exe"
    import os
    import subprocess
    import sys
    
    # If not running in the gpu_env Conda interpreter, respawn in that interpreter
    current_exe = os.path.abspath(sys.executable).lower()
    target_exe = os.path.abspath(conda_python).lower()
    
    if current_exe != target_exe and os.path.exists(conda_python):
        logger.info("Current interpreter is %s. Respawning in Conda GPU interpreter: %s", sys.executable, conda_python)
        try:
            # Re-run the command using Conda python. 
            # If argv[0] is the console script wrapper, we run it as a module: python -m facevault.main
            import argparse
            script_name = os.path.basename(sys.argv[0]).lower()
            if script_name.startswith("facevault"):
                args = [conda_python, "-m", "facevault.main"] + sys.argv[1:]
            else:
                args = [conda_python] + sys.argv
                
            ret = subprocess.call(args)
            sys.exit(ret)
        except Exception as e:
            logger.error("Failed to respawn in Conda interpreter: %s", e)
            # Fallback to current process if respawn fails
            pass
            
    if ctx.invoked_subcommand is None:
        # Default: launch gRPC server
        ctx.invoke(run_grpc)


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


@cli.command("run-grpc")
def run_grpc() -> None:
    """Start the gRPC server to interface with the C# WinUI 3 Frontend."""
    from facevault.db.database import init_db
    from facevault.service.backend_instance import BackendInstanceLock
    from facevault.service.grpc_server import serve
    with BackendInstanceLock.acquire() as instance_lock:
        if not instance_lock.acquired:
            logger.info("FaceVault backend is already running; skipping duplicate launch")
            return

        init_db()
        click.echo("Starting FaceVault gRPC Server...")
        server = serve()
        try:
            shutdown_requested = getattr(server, "_shutdown_requested", None)
            if shutdown_requested is None:
                server.wait_for_termination()
            else:
                while not shutdown_requested.wait(0.25):
                    pass
                # The RPC handler has returned by the time the polling interval
                # elapses; now allow active work up to the configured grace period.
                time.sleep(0.25)
                server.stop(60)
        except KeyboardInterrupt:
            # Allow active RPCs/background jobs to finish during controlled shutdown.
            server.stop(60)
        finally:
            runner = getattr(server, "_refinement_scheduler_runner", None)
            if runner is not None:
                runner.stop()
            proxy = getattr(server, "_named_pipe_proxy", None)
            if proxy is not None:
                proxy.stop()
            click.echo("gRPC Server stopped.")


if __name__ == "__main__":
    cli()

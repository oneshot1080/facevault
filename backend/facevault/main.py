"""FaceVault CLI entry point."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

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
        # Default: launch TUI
        ctx.invoke(tui)


@cli.command()
def tui() -> None:
    """Launch the interactive TUI."""
    from facevault.db.database import init_db
    from facevault.tui.app import FaceVaultApp

    init_db()
    app = FaceVaultApp()
    app.run()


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


@cli.command()
@click.argument("path", type=click.Path(exists=True))
def scan(path: str) -> None:
    """Quick scan a single directory from the command line (no TUI)."""
    from facevault.db.database import init_db, get_session
    from facevault.db.models import Person, ExcludeFolder
    from facevault.config import Config
    from facevault.engine.face_engine import FaceEngine, PersonRecord
    from facevault.engine.scanner import PhotoScanner, ScanProgress

    init_db()
    session = get_session()
    cfg     = Config(session)

    click.echo(f"Initialising engine ({cfg.gpu_backend})...")
    engine = FaceEngine(backend=cfg.gpu_backend, threshold=cfg.threshold)
    backend = engine.initialize()
    click.echo(f"Engine ready (backend: {backend})")

    persons = []
    for p in session.query(Person).all():
        cents = FaceEngine.centroids_from_json(p.embedding_centroids)
        persons.append(PersonRecord(id=p.id, name=p.name,
                                    embedding_centroids=cents,
                                    sample_count=p.sample_count))

    exclude_dirs = [Path(r.path) for r in session.query(ExcludeFolder).all()]
    cfg.ensure_output_dirs()

    scanner  = PhotoScanner(
        engine=engine,
        output_dir=Path.home() / "Downloads" / "DEMO",
        threshold=cfg.threshold,
        unknown_subdir=cfg.unknown_subdir,
        new_faces_subdir=cfg.new_faces_subdir,
        no_face_subdir=cfg.no_face_subdir,
        session=session,
        scan_depth=cfg.scan_depth,
    )
    progress = ScanProgress()

    def on_result(r) -> None:
        icon = {"moved": "✅", "new_face": "🔶", "no_face": "⬜", "error": "❌"}.get(
            r.status, "•"
        )
        click.echo(f"  {icon} {Path(r.photo_path).name} → {r.person_name or r.status}")

    click.echo(f"\nScanning: {path}")
    try:
        from facevault.audit import log_audit_event
        log_audit_event("app_start", {"mode": "cli_scan", "path": path})
    except Exception:
        pass

    results = scanner.scan(
        scan_paths=[Path(path)],
        exclude_paths=exclude_dirs,
        persons=persons,
        progress=progress,
        on_result=on_result,
    )

    session.close()
    try:
        from facevault.audit import log_audit_event
        log_audit_event("app_stop", {"mode": "cli_scan", "path": path})
    except Exception:
        pass

    click.echo(
        f"\nDone! Total={progress.total}  Moved={progress.moved}  "
        f"New={progress.fallback}  Errors={progress.errors}"
    )


@cli.command("sync-demo")
def sync_demo() -> None:
    """Sync and merge Downloads/DEMO into Downloads/TONG_HOP_ANH."""
    from facevault.db.database import init_db, get_session
    from facevault.config import Config
    from facevault.engine.face_engine import FaceEngine
    from facevault.engine.sync_demo import merge_demo_to_main

    init_db()
    session = get_session()
    cfg     = Config(session)

    click.echo(f"Initialising engine ({cfg.gpu_backend})...")
    engine = FaceEngine(backend=cfg.gpu_backend, threshold=cfg.threshold)
    engine.initialize()

    click.echo("Syncing from Downloads/DEMO to Downloads/TONG_HOP_ANH...")
    res = merge_demo_to_main(session, engine)
    
    if res["status"] == "success":
        click.echo(f"Successfully moved {res['moved_files']} file(s)!")
        if res["collisions_resolved"] > 0:
            click.echo(f"Resolved {res['collisions_resolved']} name collision(s).")
    else:
        click.echo(f"Error: {res.get('message')}", err=True)
    
    session.close()


@cli.command("run-grpc")
def run_grpc() -> None:
    """Start the gRPC server to interface with the C# WinUI 3 Frontend."""
    from facevault.db.database import init_db
    from facevault.service.grpc_server import serve
    import time

    init_db()
    click.echo("Starting FaceVault gRPC Server...")
    
    server = serve()
    try:
        while True:
            time.sleep(86400)
    except KeyboardInterrupt:
        server.stop(0)
        click.echo("gRPC Server stopped.")


if __name__ == "__main__":
    cli()

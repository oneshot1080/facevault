"""Scan control screen."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Container, Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import Button, Label, ProgressBar, RichLog, Rule, Static


class ScanScreen(Container):
    """Scan control: configure paths, run scan, show progress."""

    TITLE = "Scan"

    _stop_flag: list[bool] = []
    _scan_thread: Optional[threading.Thread] = None

    def compose(self) -> ComposeResult:
        yield Label("Scan Photos", classes="section-title")
        yield Label("Detect and classify faces in your scan folders.",
                    classes="section-subtitle")

        with Horizontal():
            yield Button("▶ Start Scan",  id="btn-scan-start",  classes="")
            yield Button("⏹ Stop",        id="btn-scan-stop",   classes="")
            yield Button("↻ Refresh DB",  id="btn-scan-refresh", classes="")

        yield Rule()

        yield Label("", id="scan-status-label")
        yield ProgressBar(id="scan-progress", total=100, show_percentage=True)
        yield Label("", id="scan-current-file")

        yield Rule()

        yield Label("Scan Log", classes="section-title")
        yield RichLog(id="scan-log", highlight=True, markup=True)

    def on_mount(self) -> None:
        self.query_one("#btn-scan-stop", Button).disabled = True
        self._update_status_idle()

    def _update_status_idle(self) -> None:
        self.query_one("#scan-status-label", Label).update(
            "[dim]Status: Idle — press Start Scan to begin[/dim]"
        )

    # ------------------------------------------------------------------

    @on(Button.Pressed, "#btn-scan-start")
    def start_scan(self) -> None:
        if self._scan_thread and self._scan_thread.is_alive():
            self.app.notify("Scan already running", severity="warning")
            return

        self.query_one("#btn-scan-start", Button).disabled = True
        self.query_one("#btn-scan-stop",  Button).disabled = False
        log = self.query_one("#scan-log", RichLog)
        log.clear()
        log.write("[bold green]Starting scan...[/bold green]")

        self._stop_flag = [False]
        self._scan_thread = threading.Thread(
            target=self._run_scan, daemon=True
        )
        self._scan_thread.start()

    @on(Button.Pressed, "#btn-scan-stop")
    def stop_scan(self) -> None:
        if self._stop_flag:
            self._stop_flag[0] = True
        self.app.notify("Stop requested", severity="warning")

    @on(Button.Pressed, "#btn-scan-refresh")
    def refresh_db_counts(self) -> None:
        """Trigger dashboard refresh."""
        try:
            dash = self.app.query_one("DashboardScreen")
            dash.refresh_stats()
        except Exception:
            pass
        self.app.notify("Stats refreshed")

    # ------------------------------------------------------------------

    def _run_scan(self) -> None:
        """Runs in a background thread."""
        try:
            from facevault.db.database import get_session
            from facevault.db.models import ScanFolder, ExcludeFolder, Person, Photo
            from facevault.config import Config
            from facevault.engine.face_engine import FaceEngine, PersonRecord
            from facevault.engine.scanner import PhotoScanner, ScanProgress
            from datetime import datetime, timezone
            import json

            self.app.call_from_thread(self._log, "[blue]Connecting to database...[/blue]")
            session = get_session()
            try:
                cfg = Config(session)

                engine = getattr(self.app, "face_engine", None)
                if engine is None:
                    self.app.call_from_thread(self._log, "[red]Face engine not ready[/red]")
                    return
                
                self.app.call_from_thread(
                    self._log,
                    f"[blue]Face engine ready (backend: {engine._active_backend.upper()}, GPU Device: {engine.device_id})[/blue]"
                )

                # Load persons
                self.app.call_from_thread(self._log, "[blue]Loading face profiles...[/blue]")
                persons = []
                for p in session.query(Person).all():
                    cents = engine.centroids_from_json(p.embedding_centroids)
                    cluster_t = None
                    if p.dynamic_cluster_thresholds:
                        try:
                            # Parse JSON dict mapping cluster index (string in JSON) to float threshold
                            raw_dict = json.loads(p.dynamic_cluster_thresholds)
                            cluster_t = {int(k): float(v) for k, v in raw_dict.items()}
                        except Exception:
                            cluster_t = None
                    persons.append(PersonRecord(id=p.id, name=p.name,
                                                 embedding_centroids=cents,
                                                 sample_count=p.sample_count,
                                                 custom_threshold=p.custom_threshold,
                                                 dynamic_threshold=p.dynamic_threshold,
                                                 dynamic_cluster_thresholds=cluster_t))
                
                self.app.call_from_thread(
                    self._log,
                    f"[blue]Loaded {len(persons)} face profile(s) from database.[/blue]"
                )

                scan_dirs    = [Path(r.path) for r in session.query(ScanFolder).filter_by(enabled=True)]
                exclude_dirs = [Path(r.path) for r in session.query(ExcludeFolder).all()]

                if not scan_dirs:
                    self.app.call_from_thread(
                        self._log,
                        "[yellow]No scan folders configured. Add them in Folders tab.[/yellow]"
                    )
                    return

                self.app.call_from_thread(
                    self._log,
                    f"[blue]Scanning {len(scan_dirs)} source directory(s) for images...[/blue]"
                )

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

                cfg.ensure_output_dirs()

                def on_start(total_files: int) -> None:
                    self.app.call_from_thread(self._init_progress, total_files)

                def on_log(msg: str) -> None:
                    self.app.call_from_thread(self._log, msg)

                def on_result(r) -> None:
                    if r.status == "processing":
                        self.app.call_from_thread(self._update_processing_file, r.photo_path)
                        return

                    # Persist photo to DB
                    photo = Photo(
                        original_path=r.photo_path,
                        current_path=r.dest_path,
                        person_id=r.person_id,
                        confidence=r.confidence,
                        status=r.status,
                        has_face=r.has_face,
                        face_count=r.face_count,
                        processed_at=datetime.now(timezone.utc),
                    )
                    session.merge(photo)
                    session.commit()

                    color = {
                        "moved":    "green",
                        "new_face": "yellow",
                        "no_face":  "dim",
                        "error":    "red",
                    }.get(r.status, "white")

                    name = r.person_name or r.status
                    msg  = f"[{color}]{Path(r.photo_path).name}[/{color}] → {name}"

                    self.app.call_from_thread(self._update_progress, progress, msg)

                scanner.scan(
                    scan_paths=scan_dirs,
                    exclude_paths=exclude_dirs,
                    persons=persons,
                    progress=progress,
                    on_result=on_result,
                    on_start=on_start,
                    on_log=on_log,
                    stop_flag=self._stop_flag,
                )

            except Exception as exc:
                self.app.call_from_thread(
                    self._log, f"[bold red]Scan error: {exc}[/bold red]"
                )
            finally:
                session.close()
                aborted = bool(self._stop_flag and self._stop_flag[0])
                self.app.call_from_thread(self._scan_finished, aborted)
        except Exception as startup_exc:
            self.app.call_from_thread(
                self._log, f"[bold red]Scan thread startup error: {startup_exc}[/bold red]"
            )
            self.app.call_from_thread(self._scan_finished, True)

    def _init_progress(self, total: int) -> None:
        try:
            pb = self.query_one("#scan-progress", ProgressBar)
            pb.update(total=total, progress=0)
            self.query_one("#scan-status-label", Label).update(
                f"Processing 0/{total} — Moved: 0  New: 0  Errors: 0"
            )
            self._log(f"[bold blue]Found {total} images to scan.[/bold blue]")
        except Exception:
            pass

    def _update_processing_file(self, photo_path: str) -> None:
        try:
            name = Path(photo_path).name
            self.query_one("#scan-current-file", Label).update(
                f"⏳ Scanning: {name}"
            )
        except Exception:
            pass

    def _update_progress(self, progress, msg: str) -> None:
        try:
            pb = self.query_one("#scan-progress", ProgressBar)
            pb.update(total=progress.total, progress=progress.processed)

            self.query_one("#scan-status-label", Label).update(
                f"Processing {progress.processed}/{progress.total} — "
                f"Moved: {progress.moved}  New: {progress.fallback}  Errors: {progress.errors}"
            )
            self.query_one("#scan-current-file", Label).update(
                f"► Done: {progress.current_file}"
            )
            self._log(msg)
        except Exception:
            pass

    def _scan_finished(self, aborted: bool = False) -> None:
        try:
            self.query_one("#btn-scan-start", Button).disabled = False
            self.query_one("#btn-scan-stop",  Button).disabled = True
            
            if aborted:
                self._log("[bold red]Scan stopped by user ⏹[/bold red]")
                self.query_one("#scan-status-label", Label).update(
                    "Status: Scan stopped"
                )
            else:
                self._log("[bold green]Scan complete ✔[/bold green]")
                self.query_one("#scan-status-label", Label).update(
                    "Status: Scan complete"
                )
            self.query_one("#scan-current-file", Label).update("")
        except Exception:
            pass

    def _log(self, msg: str) -> None:
        try:
            self.query_one("#scan-log", RichLog).write(msg)
        except Exception:
            pass

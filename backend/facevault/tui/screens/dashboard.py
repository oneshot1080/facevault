"""Dashboard screen — overview stats and recent activity log."""
from __future__ import annotations

from textual import on
from textual.app import ComposeResult
from textual.containers import Container, Horizontal, Vertical
from textual.widgets import Button, Label, RichLog, Rule, Static
from textual.reactive import reactive


class StatCard(Static):
    """One stat tile on the dashboard."""
    DEFAULT_CSS = """
    StatCard {
        background: #1a1a2e;
        border: solid #2d2d44;
        padding: 1 2;
        margin-right: 1;
        width: 1fr;
        height: 7;
        content-align: center middle;
    }
    StatCard:hover { border: solid #7c3aed; }
    """

    value = reactive("—")

    def __init__(self, icon: str, initial_value: str, label: str, **kw) -> None:
        super().__init__(**kw)
        self._icon  = icon
        self.value = initial_value
        self._label = label

    def compose(self) -> ComposeResult:
        yield Label(f"{self._icon}  {self.value}", classes="stat-value")
        yield Label(self._label, classes="stat-label")

    def watch_value(self, new_val: str) -> None:
        try:
            self.query_one(".stat-value", Label).update(f"{self._icon}  {new_val}")
        except Exception:
            pass


class DashboardScreen(Container):
    """Main dashboard."""

    TITLE = "Dashboard"

    def compose(self) -> ComposeResult:
        yield Label("Dashboard", classes="section-title")
        with Horizontal(classes="stats-row"):
            yield StatCard("📷", "—", "Total Photos",   id="stat-photos")
            yield StatCard("👥", "—", "Persons",        id="stat-persons")
            yield StatCard("❓", "—", "New Faces",      id="stat-new-faces")
            yield StatCard("✅", "—", "Moved Today",    id="stat-moved")
        with Horizontal(id="dashboard-actions", classes="action-row"):
            yield Button("🔄 Sync DEMO to TONG_HOP_ANH", id="btn-sync-demo", variant="primary")
        yield Rule()
        yield Label("Recent Activity", classes="section-title")
        yield RichLog(id="dashboard-log", highlight=True, markup=True)

    @on(Button.Pressed, "#btn-sync-demo")
    def on_sync_demo(self) -> None:
        self.app.notify("Syncing Downloads/DEMO to Downloads/TONG_HOP_ANH...", severity="information")
        self.log_event("[blue]Starting synchronization from Downloads/DEMO...[/blue]")
        
        import threading
        def worker():
            from facevault.db.database import get_session
            from facevault.engine.sync_demo import merge_demo_to_main
            
            session = get_session()
            try:
                engine = getattr(self.app, "face_engine", None)
                if engine is None:
                    self.app.call_from_thread(self.app.notify, "Face engine not initialized yet", severity="error")
                    self.app.call_from_thread(self.log_event, "[red]Error: Face engine not initialized[/red]")
                    return
                def progress_cb(current, total, message):
                    self.app.call_from_thread(self.log_event, f"[cyan]({current}/{total})[/cyan] {message}")

                res = merge_demo_to_main(session, engine, progress_cb=progress_cb)
                if res["status"] == "success":
                    self.app.call_from_thread(
                        self.app.notify,
                        f"Demo Sync Complete! Moved {res['moved_files']} files.",
                        severity="information"
                    )
                    self.app.call_from_thread(
                        self.log_event,
                        f"[green]Sync completed successfully. Moved {res['moved_files']} files, resolved {res['collisions_resolved']} collisions.[/green]"
                    )
                    self.app.call_from_thread(self.refresh_stats)
                else:
                    msg = res.get('message', 'Unknown error')
                    self.app.call_from_thread(self.app.notify, f"Demo Sync Failed: {msg}", severity="error")
                    self.app.call_from_thread(self.log_event, f"[red]Error: {msg}[/red]")
            except Exception as e:
                self.app.call_from_thread(self.app.notify, f"Sync error: {e}", severity="error")
                self.app.call_from_thread(self.log_event, f"[red]Exception: {e}[/red]")
            finally:
                session.close()
                
        threading.Thread(target=worker, daemon=True).start()

    def on_mount(self) -> None:
        self.refresh_stats()

    def refresh_stats(self) -> None:
        """Pull stats from DB and update cards."""
        try:
            from facevault.db.database import get_session
            from facevault.db.models import Person, Photo
            from sqlalchemy import func, select

            session = get_session()
            try:
                n_photos  = session.execute(select(func.count()).select_from(Photo)).scalar_one()
                n_persons = session.execute(select(func.count()).select_from(Person)).scalar_one()
                n_new     = session.execute(
                    select(func.count()).select_from(Photo)
                    .where(Photo.status == "new_face")
                ).scalar_one()
                from datetime import datetime, date
                today_start = datetime.combine(date.today(), datetime.min.time())
                n_moved = session.execute(
                    select(func.count()).select_from(Photo)
                    .where(Photo.status == "moved")
                    .where(Photo.processed_at >= today_start)
                ).scalar_one()
            finally:
                session.close()

            self.query_one("#stat-photos",    StatCard).value = str(n_photos)
            self.query_one("#stat-persons",   StatCard).value = str(n_persons)
            self.query_one("#stat-new-faces", StatCard).value = str(n_new)
            self.query_one("#stat-moved",     StatCard).value = str(n_moved)
        except Exception:
            pass

    def log_event(self, message: str) -> None:
        try:
            log = self.query_one("#dashboard-log", RichLog)
            from datetime import datetime
            ts = datetime.now().strftime("%H:%M:%S")
            log.write(f"[dim]{ts}[/dim] {message}")
        except Exception:
            pass

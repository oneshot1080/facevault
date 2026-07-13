"""Main Textual application for FaceVault."""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Optional

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import ContentSwitcher, Footer, Header, Label, Rule

from facevault.tui.widgets.gpu_monitor import GpuMonitorWidget
from facevault.tui.screens.dashboard import DashboardScreen
from facevault.tui.screens.persons  import PersonsScreen
from facevault.tui.screens.scan     import ScanScreen
from facevault.tui.screens.folders  import FoldersScreen
from facevault.tui.screens.settings import SettingsScreen
from facevault.tui.screens.history  import HistoryScreen
from facevault.tui.screens.audit    import AuditScreen
from facevault.tui.screens.gpu_test import GpuTestScreen
from facevault.tui.screens.data     import DataScreen

logger = logging.getLogger(__name__)

# Monkeypatch RichLog.write to automatically write TUI logs to the main log file
from rich.text import Text
from textual.widgets import RichLog

_orig_write = RichLog.write

def _logging_write(self, content, *args, **kwargs):
    res = _orig_write(self, content, *args, **kwargs)
    try:
        # Convert content to plain text, stripping Rich markup
        if isinstance(content, Text):
            plain_text = content.plain
        else:
            plain_text = Text.from_markup(str(content)).plain
        
        # Log to the standard facevault.log file
        logging.getLogger("facevault.tui").info(f"[{self.id or 'tui'}] {plain_text.strip()}")
    except Exception:
        pass
    return res

RichLog.write = _logging_write

# Sidebar navigation items: (label, screen_class, key)
NAV_ITEMS: list[tuple[str, type, str]] = [
    ("🏠  Dashboard",  DashboardScreen, "d"),
    ("👥  Persons",    PersonsScreen,   "p"),
    ("🔍  Scan",       ScanScreen,      "s"),
    ("📂  Folders",    FoldersScreen,   "f"),
    ("⚙   Settings",  SettingsScreen,  "e"),
    ("🕒  History",    HistoryScreen,   "h"),
    ("📋  Audit Log",  AuditScreen,     "a"),
    ("📊  Data",       DataScreen,      "r"),
    ("⚡  GPU Test",   GpuTestScreen,   "g"),
]


class FaceVaultApp(App):
    """FaceVault TUI — face-recognition photo organiser."""

    CSS_PATH    = "styles.tcss"
    TITLE       = "FaceVault"
    SUB_TITLE   = "Intel Arc A370M · Face Recognition Photo Organiser"

    BINDINGS = [
        Binding("d", "nav_dashboard",  "Dashboard",  show=True),
        Binding("p", "nav_persons",    "Persons",    show=True),
        Binding("s", "nav_scan",       "Scan",       show=True),
        Binding("f", "nav_folders",    "Folders",    show=True),
        Binding("e", "nav_settings",   "Settings",   show=True),
        Binding("h", "nav_history",    "History",    show=True),
        Binding("a", "nav_audit",      "Audit Log",  show=True),
        Binding("r", "nav_data",       "Data",       show=True),
        Binding("g", "nav_gputest",    "GPU Test",   show=True),
        Binding("q", "quit",           "Quit",       show=True),
        Binding("ctrl+r", "refresh",   "Refresh",    show=False),
    ]

    # Shared engine (set after async init)
    face_engine = None
    _current_screen_class: type = DashboardScreen

    # ------------------------------------------------------------------
    # Compose
    # ------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)

        with Horizontal(id="app-body"):
            # Sidebar
            with Vertical(id="sidebar"):
                yield Label("⬡ FaceVault", id="sidebar-title")
                for label, screen_cls, key in NAV_ITEMS:
                    yield Label(
                        f"[{key.upper()}] {label}",
                        id=f"nav-{screen_cls.__name__.lower().replace('screen','')}",
                        classes="nav-btn",
                    )
                yield Rule()
                yield GpuMonitorWidget("GPU: …", id="gpu-monitor")

            # Content switcher for persistent tab screens
            with ContentSwitcher(id="content", initial="dashboard"):
                yield DashboardScreen(id="dashboard")
                yield PersonsScreen(id="persons")
                yield ScanScreen(id="scan")
                yield FoldersScreen(id="folders")
                yield SettingsScreen(id="settings")
                yield HistoryScreen(id="history")
                yield AuditScreen(id="audit")
                yield DataScreen(id="data")
                yield GpuTestScreen(id="gputest")

        yield Footer()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_mount(self) -> None:
        try:
            from facevault.audit import log_audit_event
            log_audit_event("app_start", {"mode": "tui"})
        except Exception:
            pass
        self._highlight_nav(DashboardScreen)
        threading.Thread(target=self._init_engine, daemon=True).start()

    def on_unmount(self) -> None:
        try:
            from facevault.audit import log_audit_event
            log_audit_event("app_stop", {"mode": "tui"})
        except Exception:
            pass

    def _init_engine(self) -> None:
        """Initialise FaceEngine in background so TUI stays responsive."""
        try:
            from facevault.db.database import get_session
            from facevault.config import Config
            from facevault.engine.face_engine import FaceEngine

            session = get_session()
            cfg     = Config(session)
            session.close()

            engine = FaceEngine(
                backend=cfg.gpu_backend,
                threshold=cfg.threshold,
                device_id=cfg.gpu_device_id,
            )
            backend = engine.initialize()
            self.face_engine = engine
            self.call_from_thread(
                self.notify,
                f"Face engine ready (backend: {backend}, GPU: {cfg.gpu_device_id})",
                severity="information",
            )
        except Exception as exc:
            logger.error("Engine init failed: %s", exc)
            self.call_from_thread(
                self.notify,
                f"Engine init failed: {exc}",
                severity="error",
            )

    def log_event(self, message: str) -> None:
        """Log event to dashboard screen if it exists."""
        try:
            dashboard = self.query_one("#dashboard", DashboardScreen)
            dashboard.log_event(message)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Navigation helpers
    # ------------------------------------------------------------------

    def _switch_to(self, screen_cls: type) -> None:
        switcher = self.query_one("#content", ContentSwitcher)
        screen_id = screen_cls.__name__.lower().replace("screen", "")
        
        if switcher.current == screen_id:
            return
            
        switcher.current = screen_id
        self._current_screen_class = screen_cls
        self._highlight_nav(screen_cls)

        # Trigger refresh on target tab screens if they support it
        active_screen = switcher.query_one(f"#{screen_id}")
        if hasattr(active_screen, "load_persons"):
            active_screen.load_persons()
        if hasattr(active_screen, "load_all"):
            active_screen.load_all()
        if hasattr(active_screen, "_load_settings"):
            active_screen._load_settings()
        if hasattr(active_screen, "_load_config_info"):
            active_screen._load_config_info()
        if hasattr(active_screen, "load_audit_logs"):
            active_screen.load_audit_logs()

    def _highlight_nav(self, active_cls: type) -> None:
        for label, cls, _ in NAV_ITEMS:
            nav_id = f"nav-{cls.__name__.lower().replace('screen','')}"
            try:
                btn = self.query_one(f"#{nav_id}", Label)
                if cls == active_cls:
                    btn.add_class("-active")
                else:
                    btn.remove_class("-active")
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Action handlers (keyboard shortcuts)
    # ------------------------------------------------------------------

    def action_nav_dashboard(self) -> None:
        self._switch_to(DashboardScreen)

    def action_nav_persons(self) -> None:
        self._switch_to(PersonsScreen)

    def action_nav_scan(self) -> None:
        self._switch_to(ScanScreen)

    def action_nav_folders(self) -> None:
        self._switch_to(FoldersScreen)

    def action_nav_settings(self) -> None:
        self._switch_to(SettingsScreen)

    def action_nav_history(self) -> None:
        self._switch_to(HistoryScreen)

    def action_nav_audit(self) -> None:
        self._switch_to(AuditScreen)

    def action_nav_data(self) -> None:
        self._switch_to(DataScreen)

    def action_nav_gputest(self) -> None:
        self._switch_to(GpuTestScreen)

    def action_refresh(self) -> None:
        try:
            switcher = self.query_one("#content", ContentSwitcher)
            if not switcher.current:
                return
            screen = switcher.query_one(f"#{switcher.current}")
            if hasattr(screen, "load_persons"):
                screen.load_persons()
            if hasattr(screen, "load_all"):
                screen.load_all()
            if hasattr(screen, "load_history"):
                screen.load_history()
            if hasattr(screen, "load_audit_logs"):
                screen.load_audit_logs()
            if hasattr(screen, "refresh_stats"):
                screen.refresh_stats()
            self.notify("Refreshed ✔")
        except Exception as exc:
            self.notify(f"Refresh failed: {exc}", severity="error")

    # ------------------------------------------------------------------
    # Click nav labels
    # ------------------------------------------------------------------

    def on_click(self, event: events.Click) -> None:
        if event.widget is None or event.widget.id is None:
            return
        for label, cls, _ in NAV_ITEMS:
            nav_id = f"nav-{cls.__name__.lower().replace('screen','')}"
            if event.widget.id == nav_id:
                self._switch_to(cls)
                break

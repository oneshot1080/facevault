"""Folders management screen (scan dirs + exclude dirs)."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from textual import on
from textual.app import ComposeResult
from textual.containers import Container, Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Label, Rule, Switch


class AddFolderModal(ModalScreen):
    """Generic 'enter a folder path' modal."""

    def __init__(self, title: str, placeholder: str = "C:\\path\\to\\folder", **kw) -> None:
        super().__init__(**kw)
        self._title       = title
        self._placeholder = placeholder

    def compose(self) -> ComposeResult:
        from textual.containers import Container
        with Container(classes="modal-box"):
            yield Label(self._title, classes="modal-title")
            yield Label("Folder path:")
            from facevault.tui.widgets.path_suggester import PathSuggester
            yield Input(placeholder=self._placeholder, id="folder-input", suggester=PathSuggester(only_dirs=True))
            yield Rule()
            with Horizontal():
                yield Button("Add", variant="primary", id="btn-ok")
                yield Button("Cancel", id="btn-cancel")

    @on(Button.Pressed, "#btn-cancel")
    def cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-ok")
    def ok(self) -> None:
        path = self.query_one("#folder-input", Input).value.strip()
        if not path:
            self.app.notify("Path cannot be empty", severity="error")
            return
        self.dismiss(path)


class FoldersScreen(Container):
    """Manage scan folders and exclude folders."""

    TITLE = "Folders"

    def compose(self) -> ComposeResult:
        yield Label("Folder Management", classes="section-title")

        # --- Scan Folders ---
        yield Label("📂 Scan Folders", classes="section-title")
        yield Label(
            "Directories that will be scanned for photos.",
            classes="section-subtitle",
        )
        with Horizontal():
            yield Button("+ Add Scan Folder",   id="btn-add-scan")
            yield Button("Toggle Enable",        id="btn-toggle-scan")
            yield Button("🗑 Remove",            id="btn-del-scan", classes="")
        yield DataTable(id="scan-table", cursor_type="row")

        yield Rule()

        # --- Exclude Folders ---
        yield Label("🚫 Exclude Folders", classes="section-title")
        yield Label(
            "Sub-directories to skip during scanning (e.g. Recycle Bin, temp).",
            classes="section-subtitle",
        )
        with Horizontal():
            yield Button("+ Add Exclude Folder", id="btn-add-exclude")
            yield Button("🗑 Remove",            id="btn-del-exclude", classes="")
        yield DataTable(id="exclude-table", cursor_type="row")

    def on_mount(self) -> None:
        self._setup_tables()
        self.load_all()

    # ------------------------------------------------------------------

    def _setup_tables(self) -> None:
        st = self.query_one("#scan-table", DataTable)
        st.add_columns("ID", "Path", "Enabled", "Last Scanned")

        et = self.query_one("#exclude-table", DataTable)
        et.add_columns("ID", "Path", "Added")

    def load_all(self) -> None:
        self._load_scan_folders()
        self._load_exclude_folders()

    def _load_scan_folders(self) -> None:
        from facevault.db.database import get_session
        from facevault.db.models import ScanFolder

        st = self.query_one("#scan-table", DataTable)
        st.clear()

        session = get_session()
        try:
            for r in session.query(ScanFolder).order_by(ScanFolder.path).all():
                enabled = "✅" if r.enabled else "❌"
                scanned = r.last_scanned.strftime("%Y-%m-%d %H:%M") if r.last_scanned else "Never"
                st.add_row(str(r.id), r.path, enabled, scanned, key=str(r.id))
        finally:
            session.close()

    def _load_exclude_folders(self) -> None:
        from facevault.db.database import get_session
        from facevault.db.models import ExcludeFolder

        et = self.query_one("#exclude-table", DataTable)
        et.clear()

        session = get_session()
        try:
            for r in session.query(ExcludeFolder).order_by(ExcludeFolder.path).all():
                added = r.created_at.strftime("%Y-%m-%d")
                et.add_row(str(r.id), r.path, added, key=str(r.id))
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Scan folder handlers
    # ------------------------------------------------------------------

    @on(Button.Pressed, "#btn-add-scan")
    def add_scan_folder(self) -> None:
        def cb(path) -> None:
            if not path:
                return
            self._insert_scan_folder(path)
        self.app.push_screen(AddFolderModal("Add Scan Folder"), cb)

    def _insert_scan_folder(self, path: str) -> None:
        from facevault.db.database import get_session
        from facevault.db.models import ScanFolder
        from sqlalchemy.exc import IntegrityError

        p = Path(path)
        if not p.exists():
            self.app.notify(f"Path does not exist: {p}", severity="error")
            return

        session = get_session()
        try:
            resolved_path = str(p.resolve())
            session.add(ScanFolder(path=resolved_path))
            session.commit()
            from facevault.audit import log_audit_event
            log_audit_event("folder_added", {"type": "scan", "path": resolved_path})
            self.app.notify(f"Added scan folder: {p.name}")
        except IntegrityError:
            session.rollback()
            self.app.notify("Folder already in list", severity="warning")
        finally:
            session.close()

        self._load_scan_folders()

    @on(Button.Pressed, "#btn-toggle-scan")
    def toggle_scan_folder(self) -> None:
        row_id = self._selected_id("#scan-table")
        if row_id is None:
            self.app.notify("Select a folder first", severity="error")
            return
        from facevault.db.database import get_session
        from facevault.db.models import ScanFolder
        session = get_session()
        try:
            r = session.get(ScanFolder, row_id)
            if r:
                r.enabled = not r.enabled
                session.commit()
                from facevault.audit import log_audit_event
                log_audit_event("folder_toggled", {"type": "scan", "path": r.path, "enabled": r.enabled})
        finally:
            session.close()
        self._load_scan_folders()

    @on(Button.Pressed, "#btn-del-scan")
    def del_scan_folder(self) -> None:
        row_id = self._selected_id("#scan-table")
        if row_id is None:
            self.app.notify("Select a folder first", severity="error")
            return
        from facevault.db.database import get_session
        from facevault.db.models import ScanFolder
        session = get_session()
        try:
            r = session.get(ScanFolder, row_id)
            if r:
                path = r.path
                session.delete(r)
                session.commit()
                from facevault.audit import log_audit_event
                log_audit_event("folder_removed", {"type": "scan", "path": path})
                self.app.notify("Removed scan folder")
        finally:
            session.close()
        self._load_scan_folders()

    # ------------------------------------------------------------------
    # Exclude folder handlers
    # ------------------------------------------------------------------

    @on(Button.Pressed, "#btn-add-exclude")
    def add_exclude_folder(self) -> None:
        def cb(path) -> None:
            if not path:
                return
            self._insert_exclude_folder(path)
        self.app.push_screen(AddFolderModal("Add Exclude Folder"), cb)

    def _insert_exclude_folder(self, path: str) -> None:
        from facevault.db.database import get_session
        from facevault.db.models import ExcludeFolder
        from sqlalchemy.exc import IntegrityError

        p = Path(path)
        session = get_session()
        try:
            resolved_path = str(p.resolve())
            session.add(ExcludeFolder(path=resolved_path))
            session.commit()
            from facevault.audit import log_audit_event
            log_audit_event("folder_added", {"type": "exclude", "path": resolved_path})
            self.app.notify(f"Added exclude: {p.name}")
        except IntegrityError:
            session.rollback()
            self.app.notify("Already in exclude list", severity="warning")
        finally:
            session.close()

        self._load_exclude_folders()

    @on(Button.Pressed, "#btn-del-exclude")
    def del_exclude_folder(self) -> None:
        row_id = self._selected_id("#exclude-table")
        if row_id is None:
            self.app.notify("Select a folder first", severity="error")
            return
        from facevault.db.database import get_session
        from facevault.db.models import ExcludeFolder
        session = get_session()
        try:
            r = session.get(ExcludeFolder, row_id)
            if r:
                path = r.path
                session.delete(r)
                session.commit()
                from facevault.audit import log_audit_event
                log_audit_event("folder_removed", {"type": "exclude", "path": path})
                self.app.notify("Removed exclude folder")
        finally:
            session.close()
        self._load_exclude_folders()

    # ------------------------------------------------------------------

    def _selected_id(self, table_id: str) -> Optional[int]:
        table = self.query_one(table_id, DataTable)
        if table.cursor_row is None or table.row_count == 0:
            return None
        row = table.get_row_at(table.cursor_row)
        try:
            return int(row[0])
        except (IndexError, ValueError):
            return None

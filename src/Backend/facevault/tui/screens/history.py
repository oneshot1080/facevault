"""History & Undo screen."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from textual import on
from textual.app import ComposeResult
from textual.containers import Container, Horizontal
from textual.widgets import Button, DataTable, Label, Rule


class HistoryScreen(Container):
    """Operation history with undo support."""

    TITLE = "History"

    def compose(self) -> ComposeResult:
        yield Label("Operation History", classes="section-title")
        yield Label(
            "Last 50 operations. Select a row and press Undo to revert.",
            classes="section-subtitle",
        )
        with Horizontal():
            yield Button("↩ Undo Selected", id="btn-undo",    classes="")
            yield Button("↻ Refresh",       id="btn-refresh", classes="")
        yield Rule()
        yield DataTable(id="history-table", cursor_type="row")

    def on_mount(self) -> None:
        self._setup_table()
        self.load_history()

    def _setup_table(self) -> None:
        t = self.query_one("#history-table", DataTable)
        t.add_columns("ID", "Operation", "Details", "Reverted", "Time")

    def load_history(self) -> None:
        from facevault.db.database import get_session
        from facevault.db.models import OperationHistory

        t = self.query_one("#history-table", DataTable)
        t.clear()

        session = get_session()
        try:
            rows = (
                session.query(OperationHistory)
                .order_by(OperationHistory.created_at.desc())
                .limit(50)
                .all()
            )
            for r in rows:
                details = self._summarise(r.op_type, r.details)
                reverted = "✔ Yes" if r.reverted else "✘ No"
                time_str = r.created_at.strftime("%Y-%m-%d %H:%M:%S")
                t.add_row(
                    str(r.id),
                    r.op_type,
                    details,
                    reverted,
                    time_str,
                    key=str(r.id),
                )
        finally:
            session.close()

    @staticmethod
    def _summarise(op_type: str, details_json: str) -> str:
        try:
            d = json.loads(details_json)
            if op_type == "move_photo":
                fname = Path(d.get("dest_path", "")).name
                return f"➡ {fname}"
            elif op_type == "rename_person":
                return f"{d.get('old_name')} → {d.get('new_name')}"
            elif op_type == "delete_person":
                return f"Deleted: {d.get('name')}"
            elif op_type == "assign_person":
                return f"Assigned to {d.get('person_name')}"
            return details_json[:60]
        except Exception:
            return details_json[:60]

    @on(Button.Pressed, "#btn-refresh")
    def do_refresh(self) -> None:
        self.load_history()
        self.app.notify("History refreshed")

    @on(Button.Pressed, "#btn-undo")
    def do_undo(self) -> None:
        op_id = self._selected_op_id()
        if op_id is None:
            self.app.notify("Select an operation to undo", severity="error")
            return
        self._undo(op_id)

    def _undo(self, op_id: int) -> None:
        self.app.notify("Reverting operation...", severity="information")

        def worker():
            from facevault.db.database import get_session
            from facevault.config import Config
            from facevault.engine.organizer import FileOrganizer

            session = get_session()
            try:
                cfg       = Config(session)
                organizer = FileOrganizer(cfg.output_dir)
                success   = organizer.undo_operation(session, op_id)
                if success:
                    from facevault.audit import log_audit_event
                    log_audit_event("operation_reverted", {"operation_id": op_id})
                    self.app.call_from_thread(self.app.notify, f"Operation {op_id} reverted ✔", severity="information")
                else:
                    self.app.call_from_thread(self.app.notify, f"Could not undo operation {op_id}", severity="error")
            except Exception as e:
                self.app.call_from_thread(self.app.notify, f"Undo failed: {e}", severity="error")
            finally:
                session.close()

            self.app.call_from_thread(self.load_history)

        import threading
        threading.Thread(target=worker, daemon=True).start()

    def _selected_op_id(self) -> Optional[int]:
        t = self.query_one("#history-table", DataTable)
        if t.cursor_row is None or t.row_count == 0:
            return None
        row = t.get_row_at(t.cursor_row)
        try:
            return int(row[0])
        except (IndexError, ValueError):
            return None

"""Audit Log screen."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from textual import on
from textual.app import ComposeResult
from textual.containers import Container, Horizontal
from textual.widgets import Button, DataTable, Label, Rule


class AuditScreen(Container):
    """Audit logs viewer screen."""

    TITLE = "Audit Log"

    def compose(self) -> ComposeResult:
        yield Label("Audit Log", classes="section-title")
        yield Label(
            "System activity and operations log for auditing and compliance purposes.",
            classes="section-subtitle",
        )
        with Horizontal():
            yield Button("↻ Refresh", id="btn-refresh-audit", classes="")
        yield Rule()
        yield DataTable(id="audit-table", cursor_type="row")

    def on_mount(self) -> None:
        self._setup_table()
        self.load_audit_logs()

    def _setup_table(self) -> None:
        t = self.query_one("#audit-table", DataTable)
        t.add_columns("Time", "Event Type", "Description")

    def load_audit_logs(self) -> None:
        from facevault.db.database import get_session
        from facevault.db.models import AuditLog

        t = self.query_one("#audit-table", DataTable)
        t.clear()

        session = get_session()
        try:
            rows = (
                session.query(AuditLog)
                .order_by(AuditLog.timestamp.desc())
                .limit(100)
                .all()
            )
            for r in rows:
                desc = self._summarise_details(r.event_type, r.details)
                time_str = r.timestamp.strftime("%Y-%m-%d %H:%M:%S")
                t.add_row(
                    time_str,
                    r.event_type.upper(),
                    desc,
                    key=str(r.id),
                )
        finally:
            session.close()

    @staticmethod
    def _summarise_details(event_type: str, details_json: str) -> str:
        try:
            d = json.loads(details_json)
            if event_type == "settings_saved":
                threshold = d.get("threshold_preset", "normal")
                backend = d.get("gpu_backend", "directml")
                device = d.get("gpu_device_id", "0")
                return f"Saved settings: Output={d.get('output_dir')}, GPU={backend} (Device {device}), Threshold={threshold}"
            elif event_type == "settings_reset":
                return "Restored default settings"
            elif event_type == "folder_added":
                folder_type = d.get("type", "scan")
                return f"Added {folder_type} folder: {d.get('path')}"
            elif event_type == "folder_toggled":
                enabled_str = "Enabled" if d.get("enabled") else "Disabled"
                return f"Toggled scan folder: {d.get('path')} ({enabled_str})"
            elif event_type == "folder_removed":
                folder_type = d.get("type", "scan")
                return f"Removed {folder_type} folder: {d.get('path')}"
            elif event_type == "person_created":
                has_sample = "with sample" if d.get("has_sample") else "no sample"
                return f"Created person: '{d.get('name')}' (ID: {d.get('person_id')}, {has_sample})"
            elif event_type == "person_renamed":
                return f"Renamed person ID {d.get('person_id')}: '{d.get('old_name')}' → '{d.get('new_name')}'"
            elif event_type == "person_deleted":
                return f"Deleted person ID {d.get('person_id')}: '{d.get('name')}'"
            elif event_type == "sample_added":
                fname = Path(d.get("sample_path", "")).name
                return f"Added sample photo '{fname}' to person ID {d.get('person_id')}"
            elif event_type == "sample_removed":
                return f"Removed sample ID {d.get('sample_id')} from person ID {d.get('person_id')}"
            elif event_type == "photo_assigned":
                fname = Path(d.get("photo_path", "")).name
                created = " (created person)" if d.get("created_person") else ""
                return f"Assigned photo '{fname}' to '{d.get('person_name')}' (ID: {d.get('person_id')}){created}"
            elif event_type == "operation_reverted":
                return f"Reverted operation ID: {d.get('operation_id')}"
            elif event_type == "folders_synced":
                return f"Synced folders and retrained: New People={d.get('new_persons')}, Updated Photos={d.get('updated_photos')}, New Samples={d.get('new_samples')}"
            elif event_type == "scan_started":
                paths = ", ".join(d.get("scan_paths", []))
                return f"Started directory scan: {paths}"
            elif event_type == "scan_finished":
                status = "Aborted" if d.get("aborted") else "Completed"
                return f"Scan finished ({status}): Total={d.get('total')}, Moved={d.get('moved')}, New={d.get('new')}, Errors={d.get('errors')}"
            elif event_type == "photo_scanned":
                fname = Path(d.get("photo_path", "")).name
                status = d.get("status")
                name = f" → '{d.get('person_name')}'" if d.get("person_name") else ""
                conf = f" (conf: {d.get('confidence'):.2f})" if d.get("confidence") else ""
                err = f" | Error: {d.get('error_msg')}" if d.get("error_msg") else ""
                return f"Scanned photo '{fname}': status={status}{name}{conf}{err}"
            elif event_type == "app_start":
                return f"Application started in {d.get('mode')} mode"
            elif event_type == "app_stop":
                return f"Application stopped ({d.get('mode')} mode)"
            elif event_type == "service_start":
                return "Background folder watcher service started"
            elif event_type == "service_stop":
                return "Background folder watcher service stopped"
            
            return details_json
        except Exception:
            return details_json

    @on(Button.Pressed, "#btn-refresh-audit")
    def do_refresh(self) -> None:
        self.load_audit_logs()
        self.app.notify("Audit logs refreshed")

"""Data Analysis and Visualization Screen for FaceVault."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

import numpy as np
from sqlalchemy import select, update

from textual import on
from textual.app import ComposeResult
from textual.containers import Container, Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Label, RichLog, Rule, Static

# ---- Edit Custom Threshold Modal -------------------------------------------
class EditThresholdModal(ModalScreen):
    """Dialog to adjust custom threshold value."""
    
    def __init__(self, current_name: str, current_val: str, **kw) -> None:
        super().__init__(**kw)
        self.person_name = current_name
        self.current_val = current_val

    def compose(self) -> ComposeResult:
        with Container(classes="modal-box"):
            yield Label(f"Set custom threshold for {self.person_name}", classes="modal-title")
            yield Label("Custom Threshold (leave blank to use dynamic):")
            yield Input(value=self.current_val, placeholder="e.g. 0.50", id="thresh-input")
            yield Rule()
            with Horizontal():
                yield Button("Save", variant="primary", id="btn-save-thresh")
                yield Button("Cancel", id="btn-cancel-thresh")

    @on(Button.Pressed, "#btn-cancel-thresh")
    def cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-save-thresh")
    def save(self) -> None:
        val_str = self.query_one("#thresh-input", Input).value.strip()
        if not val_str:
            self.dismiss("")  # None
            return
        try:
            val = float(val_str)
            if not (0.0 <= val <= 1.0):
                self.app.notify("Threshold must be between 0.0 and 1.0", severity="error")
                return
            self.dismiss(val)
        except ValueError:
            self.app.notify("Please enter a valid decimal number", severity="error")


# ---- Main Data Screen ------------------------------------------------------
class DataScreen(Container):
    """Data Screen featuring sphere visualizer, EER thresholds auditor, and per-person threshold adjuster."""
    
    TITLE = "Data"
    
    DEFAULT_CSS = """
    #data-body-container {
        height: 1fr;
    }
    #data-left {
        width: 45%;
        height: 100%;
        margin-right: 2;
    }
    #data-right {
        width: 55%;
        height: 100%;
    }
    .data-sub-title {
        color: #7c3aed;
        text-style: bold;
        margin-top: 1;
        margin-bottom: 1;
    }
    .visualizer-actions-row {
        height: auto;
        margin-bottom: 1;
    }
    """

    def compose(self) -> ComposeResult:
        yield Label("Data Analysis & Calibration", classes="section-title")
        yield Label("Visualize face clusters, analyze thresholds health, and configure per-person limits.", classes="section-subtitle")

        with Horizontal(id="data-body-container"):
            # Left: Visualizer Tools and logs
            with Vertical(id="data-left"):
                yield Label("Visualization & Audits", classes="data-sub-title")
                with Horizontal(classes="visualizer-actions-row"):
                    yield Button("🔮 Visualize 3D Sphere", id="btn-viz-sphere", classes="mr-1")
                    yield Button("📊 Analyze Thresholds (EER)", id="btn-eer-audit")
                yield Rule()
                yield Label("Execution Console", classes="data-sub-title")
                yield RichLog(id="data-console-log", auto_scroll=True, max_lines=150)

            # Right: Threshold Manager table
            with Vertical(id="data-right"):
                yield Label("Custom & Dynamic Threshold Manager", classes="data-sub-title")
                yield DataTable(id="thresh-manager-table", cursor_type="row")
                with Horizontal(classes="action-row"):
                    yield Button("✏ Edit Custom Threshold", id="btn-edit-thresh", variant="primary")
                    yield Button("↻ Refresh Table", id="btn-refresh-thresh")

    def on_mount(self) -> None:
        table = self.query_one("#thresh-manager-table", DataTable)
        table.add_columns("ID", "Name", "Samples", "Mean Sim", "Cluster Thresh", "Custom Thresh")
        self.load_persons()

    def _log(self, msg: str) -> None:
        try:
            self.query_one("#data-console-log", RichLog).write(msg)
            # Write to central facevault.log file (strip Rich console color codes)
            import logging
            from rich.text import Text
            plain_text = Text.from_markup(msg).plain
            logging.getLogger("facevault.data").info(plain_text.strip())
        except Exception:
            pass

    def load_persons(self) -> None:
        """Fetch people & threshold metrics and populate the manager table asynchronously."""
        table = self.query_one("#thresh-manager-table", DataTable)
        table.clear()
        
        def run_load():
            from facevault.db.database import get_session
            from facevault.db.models import Person, PersonSample
            
            session = get_session()
            rows_to_add = []
            try:
                persons = session.query(Person).order_by(Person.name).all()
                for p in persons:
                    # Calculate current within-cluster statistics (offline computed)
                    mean_sim_str = "—"
                    if p.average_similarity is not None:
                        mean_sim_str = f"{p.average_similarity:.3f}"
                    else:
                        person_samples = session.query(PersonSample).filter(PersonSample.person_id == p.id).all()
                        if person_samples and p.embedding_centroids:
                            try:
                                cents_json = json.loads(p.embedding_centroids)
                                cents = np.array(cents_json, dtype=np.float32)
                                norms_c = np.linalg.norm(cents, axis=1, keepdims=True)
                                norm_cents = np.where(norms_c > 0, cents / norms_c, 0.0)
                                
                                embs = []
                                for s in person_samples:
                                    vec = np.array(json.loads(s.embedding), dtype=np.float32)
                                    embs.append(vec / (np.linalg.norm(vec) + 1e-8))
                                norm_embs = np.array(embs, dtype=np.float32)
                                
                                sims = [float(np.max(np.dot(norm_cents, e))) for e in norm_embs]
                                if sims:
                                    mean_sim_str = f"{np.mean(sims):.3f}"
                            except Exception:
                                pass
                    
                    dyn_thresh = "—"
                    if p.dynamic_cluster_thresholds:
                        try:
                            # Render cluster-specific thresholds (e.g. C0:0.52, C1:0.58)
                            raw_dict = json.loads(p.dynamic_cluster_thresholds)
                            dyn_thresh = ", ".join(f"C{k}:{float(v):.2f}" for k, v in raw_dict.items())
                        except Exception:
                            dyn_thresh = "—"
                    elif p.dynamic_threshold is not None:
                        dyn_thresh = f"Gen:{p.dynamic_threshold:.3f}"
                        
                    cust_thresh = f"{p.custom_threshold:.3f}" if p.custom_threshold is not None else "—"
                    
                    rows_to_add.append((
                        str(p.id),
                        p.name,
                        str(p.sample_count),
                        mean_sim_str,
                        dyn_thresh,
                        cust_thresh,
                        str(p.id)
                    ))
            except Exception as e:
                self.app.call_from_thread(self._log, f"[red]Error loading persons table: {e}[/red]")
            finally:
                session.close()
                
            # Safely add rows on UI thread
            def update_ui():
                for row in rows_to_add:
                    table.add_row(
                        row[0], row[1], row[2], row[3], row[4], row[5],
                        key=row[6]
                    )
            self.app.call_from_thread(update_ui)

        import threading
        threading.Thread(target=run_load, daemon=True).start()

    # ── Button Click Actions ──────────────────────────────────────────────────
    
    @on(Button.Pressed, "#btn-refresh-thresh")
    def on_refresh_click(self) -> None:
        self.load_persons()
        self.app.notify("Table refreshed")

    @on(Button.Pressed, "#btn-edit-thresh")
    def on_edit_threshold_click(self) -> None:
        table = self.query_one("#thresh-manager-table", DataTable)
        cursor_row = table.cursor_row
        if cursor_row is None:
            self.app.notify("Please select a person row first", severity="warning")
            return
            
        row_data = table.get_row_at(table.cursor_row)
        person_id = int(row_data[0])
        name = row_data[1]
        current_custom = row_data[5] if row_data[5] != "—" else ""
        
        def cb(new_thresh) -> None:
            if new_thresh is None:
                return # Canceled
            
            from facevault.db.database import get_session
            from facevault.db.models import Person
            
            session = get_session()
            try:
                p = session.get(Person, person_id)
                if p:
                    if new_thresh == "":
                        p.custom_threshold = None
                        self._log(f"[yellow]Cleared custom threshold for {name}[/yellow]")
                    else:
                        p.custom_threshold = float(new_thresh)
                        self._log(f"[green]Set custom threshold for {name} to {new_thresh:.3f}[/green]")
                    session.commit()
                    self.app.notify("Threshold updated successfully")
                    
                    # Log audit event
                    from facevault.audit import log_audit_event
                    log_audit_event("custom_threshold_updated", {"person_id": person_id, "name": name, "threshold": new_thresh})
            except Exception as e:
                session.rollback()
                self.app.notify(f"Failed to update threshold: {e}", severity="error")
            finally:
                session.close()
            self.load_persons()

        self.app.push_screen(EditThresholdModal(name, current_custom), cb)

    @on(Button.Pressed, "#btn-viz-sphere")
    def on_viz_sphere_click(self) -> None:
        """Trigger visualize_sphere_v2.py background analysis & display."""
        self._log("[blue]Starting 3D Sphere Embeddings Visualizer...[/blue]")
        self.app.notify("Running UMAP dimensionality reduction...", severity="information")
        
        def run():
            script_path = Path("D:/python/facevault/scripts/visualize_sphere_v2.py")
            if not script_path.exists():
                self.app.call_from_thread(self._log, f"[red]Script not found: {script_path}[/red]")
                return
            
            python_exe = "C:/Users/Admin/miniconda3/envs/gpu_env/python.exe"
            try:
                cmd = [python_exe, str(script_path)]
                self.app.call_from_thread(self._log, f"[dim]Exec: {' '.join(cmd)}[/dim]")
                
                # Start sub-process, inherit stdout/stderr
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", cwd="D:/python/facevault")
                
                # Read outputs in real-time
                for line in iter(p.stdout.readline, ""):
                    if line:
                        self.app.call_from_thread(self._log, f"  {line.strip()}")
                p.stdout.close()
                p.wait()
                
                if p.returncode == 0:
                    self.app.call_from_thread(self._log, "[green]✔ 3D Sphere visualization successfully loaded in your web browser![/green]")
                else:
                    self.app.call_from_thread(self._log, f"[red]❌ Visualizer script exited with error code {p.returncode}[/red]")
            except Exception as e:
                self.app.call_from_thread(self._log, f"[red]Exception running visualizer: {e}[/red]")
                
        threading.Thread(target=run, daemon=True).start()

    @on(Button.Pressed, "#btn-eer-audit")
    def on_eer_audit_click(self) -> None:
        """Trigger analyze_thresholds.py background simulation & HTML report generation."""
        self._log("[blue]Starting Equal Error Rate (EER) Threshold Analysis...[/blue]")
        self.app.notify("Simulating FAR/FRR statistics...", severity="information")
        
        def run():
            script_path = Path("D:/python/facevault/scripts/analyze_thresholds.py")
            if not script_path.exists():
                self.app.call_from_thread(self._log, f"[red]Script not found: {script_path}[/red]")
                return
            
            python_exe = "C:/Users/Admin/miniconda3/envs/gpu_env/python.exe"
            try:
                cmd = [python_exe, str(script_path)]
                self.app.call_from_thread(self._log, f"[dim]Exec: {' '.join(cmd)}[/dim]")
                
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", cwd="D:/python/facevault")
                
                for line in iter(p.stdout.readline, ""):
                    if line:
                        self.app.call_from_thread(self._log, f"  {line.strip()}")
                p.stdout.close()
                p.wait()
                
                if p.returncode == 0:
                    self.app.call_from_thread(self._log, "[green]✔ EER simulation complete! Interactive HTML report generated and opened in browser.[/green]")
                else:
                    self.app.call_from_thread(self._log, f"[red]❌ Threshold analysis script exited with error code {p.returncode}[/red]")
            except Exception as e:
                self.app.call_from_thread(self._log, f"[red]Exception running analysis: {e}[/red]")
                
        threading.Thread(target=run, daemon=True).start()

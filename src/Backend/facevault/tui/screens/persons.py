"""Persons CRUD screen."""
from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np

from textual import on
from textual.app import ComposeResult
from textual.containers import Container, Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Label, RichLog, Rule, Select, Static


# ---- Modal dialogs --------------------------------------------------------

class AddPersonModal(ModalScreen):
    """Dialog to create a new person."""

    def compose(self) -> ComposeResult:
        from facevault.tui.widgets.image_preview import ImagePreviewWidget
        with Container(classes="modal-box"):
            yield Label("Add New Person", classes="modal-title")
            yield Label("Name:")
            yield Input(placeholder="e.g. Nguyen Van A", id="person-name-input")
            yield Label("(Optional) Sample image path:")
            with Horizontal(classes="path-input-row"):
                from facevault.tui.widgets.path_suggester import PathSuggester
                yield Input(placeholder="C:\\path\\to\\photo.jpg", id="sample-path-input", suggester=PathSuggester(only_dirs=False))
                yield Button("📁 Browse", id="btn-browse-person")
            yield ImagePreviewWidget(id="person-preview")
            yield Rule()
            with Horizontal():
                yield Button("Create", variant="primary", id="btn-create")
                yield Button("Cancel", id="btn-cancel")

    @on(Button.Pressed, "#btn-browse-person")
    def browse_person_image(self) -> None:
        from facevault.tui.widgets.file_selector import FileSelectorModal
        def cb(selected_path: Optional[str]) -> None:
            if selected_path:
                self.query_one("#sample-path-input", Input).value = selected_path
        self.app.push_screen(FileSelectorModal(), cb)

    @on(Input.Changed, "#sample-path-input")
    def on_path_changed(self, event: Input.Changed) -> None:
        from facevault.tui.widgets.image_preview import ImagePreviewWidget
        self.query_one("#person-preview", ImagePreviewWidget).update_image(event.value.strip())

    @on(Button.Pressed, "#btn-cancel")
    def cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-create")
    def create(self) -> None:
        name = self.query_one("#person-name-input", Input).value.strip()
        sample = self.query_one("#sample-path-input", Input).value.strip()
        if not name:
            self.app.notify("Name cannot be empty", severity="error")
            return
        self.dismiss({"name": name, "sample": sample})


class RenamePersonModal(ModalScreen):
    """Dialog to rename a person."""

    def __init__(self, current_name: str, **kw) -> None:
        super().__init__(**kw)
        self._current = current_name

    def compose(self) -> ComposeResult:
        with Container(classes="modal-box"):
            yield Label(f'Rename "{self._current}"', classes="modal-title")
            yield Label("New name:")
            yield Input(value=self._current, id="rename-input")
            yield Rule()
            with Horizontal():
                yield Button("Rename", variant="primary", id="btn-rename")
                yield Button("Cancel", id="btn-cancel")

    @on(Button.Pressed, "#btn-cancel")
    def cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-rename")
    def rename(self) -> None:
        new_name = self.query_one("#rename-input", Input).value.strip()
        if not new_name or new_name == self._current:
            self.dismiss(None)
            return
        self.dismiss(new_name)


class AddSampleModal(ModalScreen):
    """Dialog to add a sample image to a person."""

    def compose(self) -> ComposeResult:
        from facevault.tui.widgets.image_preview import ImagePreviewWidget
        with Container(classes="modal-box"):
            yield Label("Add Sample Image", classes="modal-title")
            yield Label("Image path:")
            with Horizontal(classes="path-input-row"):
                from facevault.tui.widgets.path_suggester import PathSuggester
                yield Input(placeholder="C:\\path\\to\\photo.jpg", id="sample-input", suggester=PathSuggester(only_dirs=False))
                yield Button("📁 Browse", id="btn-browse-sample")
            yield ImagePreviewWidget(id="sample-preview")
            yield Rule()
            with Horizontal():
                yield Button("Add", variant="primary", id="btn-add")
                yield Button("Cancel", id="btn-cancel")

    @on(Button.Pressed, "#btn-browse-sample")
    def browse_sample_image(self) -> None:
        from facevault.tui.widgets.file_selector import FileSelectorModal
        def cb(selected_path: Optional[str]) -> None:
            if selected_path:
                self.query_one("#sample-input", Input).value = selected_path
        self.app.push_screen(FileSelectorModal(), cb)

    @on(Input.Changed, "#sample-input")
    def on_path_changed(self, event: Input.Changed) -> None:
        from facevault.tui.widgets.image_preview import ImagePreviewWidget
        self.query_one("#sample-preview", ImagePreviewWidget).update_image(event.value.strip())

    @on(Button.Pressed, "#btn-cancel")
    def cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-add")
    def add(self) -> None:
        path = self.query_one("#sample-input", Input).value.strip()
        self.dismiss(path if path else None)


class AssignPersonModal(ModalScreen):
    """Assign a New_Faces photo to an existing or new person."""

    def __init__(self, photo_path: str, persons: list[tuple[int, str]], **kw) -> None:
        super().__init__(**kw)
        self._photo_path = photo_path
        self._persons    = persons

    def compose(self) -> ComposeResult:
        with Container(classes="modal-box"):
            yield Label("Assign Face to Person", classes="modal-title")
            yield Label(f"File: {Path(self._photo_path).name}")
            yield Rule()
            opts = [(name, str(pid)) for pid, name in self._persons]
            opts.append(("(New person)", "__new__"))
            yield Select(opts, prompt="Select person", id="person-select")
            yield Input(placeholder="New person name (if creating)", id="new-person-name")
            yield Rule()
            with Horizontal():
                yield Button("Assign", variant="primary", id="btn-assign")
                yield Button("Cancel", id="btn-cancel")

    @on(Button.Pressed, "#btn-cancel")
    def cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-assign")
    def assign(self) -> None:
        sel = self.query_one("#person-select", Select)
        if sel.value == Select.BLANK:
            self.app.notify("Select a person first", severity="error")
            return
        if sel.value == "__new__":
            new_name = self.query_one("#new-person-name", Input).value.strip()
            if not new_name:
                self.app.notify("Enter a name for the new person", severity="error")
                return
            self.dismiss({"person_id": None, "new_name": new_name})
        else:
            self.dismiss({"person_id": int(sel.value), "new_name": None})


# ---- Main Screen ----------------------------------------------------------

class PersonsScreen(Container):
    """Persons CRUD + photo assignment."""

    TITLE = "Persons"
    DEFAULT_CSS = """
    #persons-body-container {
        height: 1fr;
    }
    #persons-left {
        width: 40%;
        height: 100%;
        margin-right: 2;
    }
    #persons-right {
        width: 60%;
        height: 100%;
    }
    #sync-status-lbl {
        margin-left: 2;
        padding-top: 1;
        text-style: bold;
    }
    """

    def compose(self) -> ComposeResult:
        yield Label("Persons", classes="section-title")
        yield Label("Manage known people and their face samples.", classes="section-subtitle")

        with Horizontal():
            yield Button("+ Add Person",    id="btn-add-person",    classes="")
            yield Button("✏ Rename",        id="btn-rename-person", classes="")
            yield Button("🗑 Delete",       id="btn-del-person",    classes="")
            yield Button("+ Add Sample",    id="btn-add-sample",    classes="")
            yield Button("🔄 Sync Folders", id="btn-sync-folders",  classes="")
            yield Button("↻ Refresh",      id="btn-refresh",       classes="")
            yield Label("", id="sync-status-lbl")

        yield Rule()

        with Horizontal(id="persons-body-container"):
            with Vertical(id="persons-left"):
                yield Label("Known Persons", classes="section-title")
                yield DataTable(id="persons-table", cursor_type="row")

            with Vertical(id="persons-right"):
                yield Label("Activity Log", classes="section-title")
                yield RichLog(id="persons-log", auto_scroll=True, max_lines=100)

    def on_mount(self) -> None:
        self._setup_tables()
        self.load_persons()

    # ------------------------------------------------------------------

    def _setup_tables(self) -> None:
        pt = self.query_one("#persons-table", DataTable)
        pt.add_columns("ID", "Name", "Samples", "Photos", "Added")

    def _log(self, msg: str) -> None:
        try:
            self.query_one("#persons-log", RichLog).write(msg)
        except Exception:
            pass

    def load_persons(self) -> None:
        from facevault.db.database import get_session
        from facevault.db.models import Person, Photo
        from sqlalchemy import select, func

        pt = self.query_one("#persons-table", DataTable)
        pt.clear()

        session = get_session()
        try:
            persons = session.query(Person).order_by(Person.name).all()
            for p in persons:
                n_photos = len(p.photos)
                pt.add_row(
                    str(p.id),
                    p.name,
                    str(p.sample_count),
                    str(n_photos),
                    p.created_at.strftime("%Y-%m-%d"),
                    key=str(p.id),
                )
        finally:
            session.close()

    def load_person_photos(self, person_id: int) -> None:
        from facevault.db.database import get_session
        from facevault.db.models import Photo, Person

        session = get_session()
        try:
            person = session.get(Person, person_id)
            if not person:
                return
            photos = (
                session.query(Photo)
                .filter(Photo.person_id == person_id)
                .order_by(Photo.processed_at.desc())
                .limit(100)
                .all()
            )
            self._log(f"\n[bold purple]=== Photos for {person.name} ({len(photos)} found) ===[/bold purple]")
            if not photos:
                self._log("  [dim]No classified photos found.[/dim]")
            for photo in photos:
                fname = Path(photo.current_path or photo.original_path).name
                conf  = f"{photo.confidence:.2f}" if photo.confidence else "—"
                date  = (photo.processed_at or photo.created_at).strftime("%Y-%m-%d %H:%M")
                self._log(f"  📁 {fname} (Confidence: {conf}, Status: {photo.status}, Date: {date})")
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Button handlers
    # ------------------------------------------------------------------

    @on(Button.Pressed, "#btn-refresh")
    def do_refresh(self) -> None:
        self.load_persons()
        self._log("[blue]Refreshed database tables[/blue]")
        self.app.notify("Refreshed")

    @on(Button.Pressed, "#btn-sync-folders")
    def do_sync_folders(self) -> None:
        """Trigger background synchronization of folders and retraining."""
        engine = getattr(self.app, "face_engine", None)
        if engine is None:
            self.app.notify("Face engine not ready", severity="error")
            return

        self.app.notify("Synchronising folders and retraining models...", severity="information")
        self.query_one("#sync-status-lbl", Label).update("⏳ Syncing folders...")
        self.query_one("#sync-status-lbl", Label).styles.color = "#a78bfa"  # Purple

        from facevault.db.database import get_session
        from facevault.config import Config
        from facevault.engine.sync import sync_folders_and_retrain

        def worker():
            session = get_session()
            cfg = Config(session)
            original_output_dir = cfg.get("output_dir")
            try:
                demo_dir = Path.home() / "Downloads" / "DEMO"
                cfg.set("output_dir", str(demo_dir))
                
                def progress_cb(processed, total, filename):
                    msg = f"  ⏳ Processing: {filename} ({processed}/{total})"
                    self.app.call_from_thread(self._log, msg)

                self.app.call_from_thread(self._log, "[blue]🔄 Starting folder synchronization and model retraining on DEMO...[/blue]")
                res = sync_folders_and_retrain(session, cfg, engine, progress_cb=progress_cb)
                
                # Format a user-friendly notification message
                msg = (
                    f"Sync completed! Added {res['new_persons']}, deleted {res['deleted_persons']} people | "
                    f"Updated {res['updated_photos']}, reset {res['reset_photos']} photos | "
                    f"Added {res['new_samples']} samples."
                )
                self.app.call_from_thread(self.app.notify, msg, severity="information")
                self.app.call_from_thread(self.app.log_event, f"[green]Folder Sync: {msg}[/green]")
                self.app.call_from_thread(self._log, f"[green]✔ Folder Sync Completed![/green]\n  {msg}")
                
                # Update status label
                def update_lbl_success():
                    lbl = self.query_one("#sync-status-lbl", Label)
                    lbl.update("✔ Sync completed!")
                    lbl.styles.color = "#10b981"  # Green
                self.app.call_from_thread(update_lbl_success)
                
                # Log audit event
                from facevault.audit import log_audit_event
                log_audit_event("folders_synced", res)
                
                # Refresh UI
                self.app.call_from_thread(self.load_persons)
            except Exception as e:
                self.app.call_from_thread(self.app.notify, f"Sync failed: {e}", severity="error")
                self.app.call_from_thread(self.app.log_event, f"[red]Folder Sync Failed: {e}[/red]")
                self.app.call_from_thread(self._log, f"[red]❌ Folder Sync Failed: {e}[/red]")
                
                # Update status label
                def update_lbl_fail():
                    lbl = self.query_one("#sync-status-lbl", Label)
                    lbl.update("❌ Sync failed!")
                    lbl.styles.color = "#ef4444"  # Red
                self.app.call_from_thread(update_lbl_fail)
            finally:
                if original_output_dir is not None:
                    cfg.set("output_dir", original_output_dir)
                session.close()

        import threading
        threading.Thread(target=worker, daemon=True).start()

    @on(Button.Pressed, "#btn-add-person")
    def do_add_person(self) -> None:
        def cb(result) -> None:
            if not result:
                return
            self._create_person(result["name"], result.get("sample"))
        self.app.push_screen(AddPersonModal(), cb)

    def _create_person(self, name: str, sample_path: Optional[str]) -> None:
        from facevault.db.database import get_session
        from facevault.db.models import Person
        from sqlalchemy.exc import IntegrityError

        session = get_session()
        try:
            person = Person(name=name)
            session.add(person)
            session.commit()
            person_id = person.id
            from facevault.audit import log_audit_event
            log_audit_event("person_created", {"person_id": person_id, "name": name, "has_sample": bool(sample_path)})
            self._log(f"[green]Created person: {name}[/green]")
        except IntegrityError:
            session.rollback()
            self.app.notify(f'Person "{name}" already exists', severity="error")
            return
        finally:
            session.close()

        if sample_path:
            self._add_sample(person_id, sample_path)
        else:
            self.app.notify(f'Created person "{name}"', severity="information")

        self.load_persons()

    @on(Button.Pressed, "#btn-rename-person")
    def do_rename(self) -> None:
        row = self._selected_person_row()
        if row is None:
            self.app.notify("Select a person first", severity="error")
            return
        person_id, current_name = row

        def cb(new_name) -> None:
            if not new_name:
                return
            self._rename_person(person_id, current_name, new_name)

        self.app.push_screen(RenamePersonModal(current_name), cb)

    def _rename_person(self, person_id: int, old_name: str, new_name: str) -> None:
        from facevault.db.database import get_session
        from facevault.db.models import Person, OperationHistory
        from facevault.config import Config

        session = get_session()
        try:
            person = session.get(Person, person_id)
            if not person:
                return
            cfg = Config(session)
            # Rename folder if it exists
            old_dir = cfg.output_dir / old_name
            new_dir = cfg.output_dir / new_name
            if old_dir.exists():
                old_dir.rename(new_dir)
            person.name = new_name
            person.updated_at = datetime.utcnow()
            # Record history
            session.add(OperationHistory(
                op_type="rename_person",
                details=json.dumps({
                    "person_id": person_id,
                    "old_name":  old_name,
                    "new_name":  new_name,
                }),
            ))
            session.commit()
            from facevault.audit import log_audit_event
            log_audit_event("person_renamed", {"person_id": person_id, "old_name": old_name, "new_name": new_name})
            self._log(f"[yellow]Renamed person: {old_name} ➔ {new_name}[/yellow]")
            self.app.notify(f'Renamed to "{new_name}"', severity="information")
        except Exception as e:
            session.rollback()
            self.app.notify(f"Rename failed: {e}", severity="error")
        finally:
            session.close()

        self.load_persons()

    @on(Button.Pressed, "#btn-del-person")
    def do_delete(self) -> None:
        row = self._selected_person_row()
        if row is None:
            self.app.notify("Select a person first", severity="error")
            return
        person_id, name = row
        self._delete_person(person_id, name)

    def _delete_person(self, person_id: int, name: str) -> None:
        from facevault.db.database import get_session
        from facevault.db.models import Person, Photo, OperationHistory
        from facevault.config import Config

        session = get_session()
        try:
            person = session.get(Person, person_id)
            if not person:
                return
            cfg = Config(session)
            # Unlink photos (move to new_faces)
            for photo in person.photos:
                photo.person_id  = None
                photo.status     = "new_face"

            # Delete sample files on disk
            samples_dir = Path.home() / ".facevault" / "samples" / str(person_id)
            if samples_dir.exists():
                shutil.rmtree(str(samples_dir), ignore_errors=True)

            # Record history
            session.add(OperationHistory(
                op_type="delete_person",
                details=json.dumps({"person_id": person_id, "name": name}),
            ))
            session.delete(person)
            session.commit()
            from facevault.audit import log_audit_event
            log_audit_event("person_deleted", {"person_id": person_id, "name": name})
            self._log(f"[red]Deleted person: {name}[/red]")
            self.app.notify(f'Deleted "{name}"', severity="warning")
        except Exception as e:
            session.rollback()
            self.app.notify(f"Delete failed: {e}", severity="error")
        finally:
            session.close()

        self.load_persons()

    @on(Button.Pressed, "#btn-add-sample")
    def do_add_sample(self) -> None:
        row = self._selected_person_row()
        if row is None:
            self.app.notify("Select a person first", severity="error")
            return
        person_id, _ = row

        def cb(path) -> None:
            if path:
                self._add_sample(person_id, path)

        self.app.push_screen(AddSampleModal(), cb)

    def _add_sample(self, person_id: int, sample_path: str) -> None:
        self.app.notify("Adding sample and updating model...", severity="information")

        def worker():
            from facevault.db.database import get_session
            from facevault.db.models import Person, PersonSample
            import shutil
            import numpy as np

            p = Path(sample_path)
            if not p.exists():
                self.app.call_from_thread(self.app.notify, f"File not found: {p}", severity="error")
                return

            engine = getattr(self.app, "face_engine", None)
            if engine is None:
                self.app.call_from_thread(self.app.notify, "Face engine not ready", severity="error")
                return

            try:
                result = engine.analyze_image(p)
                if not result.has_face:
                    self.app.call_from_thread(self.app.notify, "No face detected in sample image", severity="error")
                    return

                # Create private samples directory
                dest_dir = Path.home() / ".facevault" / "samples" / str(person_id)
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest_path = dest_dir / p.name

                # Resolve collision
                if dest_path.exists():
                    counter = 1
                    stem, suffix = dest_path.stem, dest_path.suffix
                    while dest_path.exists():
                        dest_path = dest_dir / f"{stem}_{counter}{suffix}"
                        counter += 1

                shutil.copy(str(p), str(dest_path))
            except Exception as e:
                self.app.call_from_thread(self.app.notify, f"Failed to process sample: {e}", severity="error")
                return

            session = get_session()
            try:
                person = session.get(Person, person_id)
                if not person:
                    return

                # Insert PersonSample(s)
                if dest_path.suffix.lower() in {".mp4", ".avi", ".mov", ".mkv", ".flv"}:
                    video_embeddings = engine.analyze_video_multiple_faces(dest_path)
                    for emb in video_embeddings:
                        sample_row = PersonSample(
                            person_id=person_id,
                            file_path=str(dest_path),
                            embedding=engine.embedding_to_json(emb)
                        )
                        session.add(sample_row)
                else:
                    sample_row = PersonSample(
                        person_id=person_id,
                        file_path=str(dest_path),
                        embedding=engine.embedding_to_json(result.embedding)
                    )
                    session.add(sample_row)
                
                session.flush()

                # Recalculate centroids from all samples using Hierarchical Agglomerative Clustering
                samples = session.query(PersonSample).filter(PersonSample.person_id == person_id).all()
                embeddings = [engine.embedding_from_json(s.embedding) for s in samples if s.embedding]
                if embeddings:
                    centroids = engine.cluster_embeddings(embeddings)
                    person.embedding_centroids = engine.centroids_to_json(centroids)
                    person.sample_count = len(embeddings)
                else:
                    person.embedding_centroids = None
                    person.sample_count = 0

                person.updated_at = datetime.utcnow()
                session.commit()

                from facevault.audit import log_audit_event
                log_audit_event("sample_added", {"person_id": person_id, "sample_path": str(dest_path.resolve())})
                self.app.call_from_thread(self.app.notify, f"Sample added (total: {person.sample_count})", severity="information")
                self.app.call_from_thread(self._log, f"[green]Added sample for {person.name} from {dest_path.name}[/green]")
            except Exception as e:
                session.rollback()
                self.app.call_from_thread(self.app.notify, f"Failed to add sample: {e}", severity="error")
            finally:
                session.close()

            # Refresh UI components
            self.app.call_from_thread(self.load_persons)

        import threading
        threading.Thread(target=worker, daemon=True).start()

    # Assign Face function is removed since Classified Photos is merged.

    # ------------------------------------------------------------------

    @on(DataTable.RowSelected, "#persons-table")
    def on_person_selected(self, event: DataTable.RowSelected) -> None:
        row = event.data_table.get_row(event.row_key)
        if row:
            person_id = int(row[0])
            self.load_person_photos(person_id)

    @on(DataTable.RowHighlighted, "#persons-table")
    def on_person_highlighted(self, event: DataTable.RowHighlighted) -> None:
        row = event.data_table.get_row(event.row_key)
        if row:
            person_id = int(row[0])
            self.load_person_photos(person_id)

    def _selected_person_row(self) -> Optional[tuple[int, str]]:
        pt = self.query_one("#persons-table", DataTable)
        if pt.cursor_row is None or pt.row_count == 0:
            return None
        row = pt.get_row_at(pt.cursor_row)
        return int(row[0]), str(row[1])

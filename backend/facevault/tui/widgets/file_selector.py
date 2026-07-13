"""Interactive File Selector modal with live image preview."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from textual import on, events
from textual.app import ComposeResult
from textual.containers import Container, Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Label, OptionList, Rule
from textual.widgets.option_list import Option

from facevault.tui.widgets.image_preview import ImagePreviewWidget


class FileSelectorModal(ModalScreen[Optional[str]]):
    """File browser modal to select an image file using Up/Down arrows and Enter."""

    DEFAULT_CSS = """
    FileSelectorModal {
        align: center middle;
    }

    #file-selector-box {
        background: #1a1a2e;
        border: round #7c3aed;
        width: 90%;
        height: 90%;
        max-width: 120;
        max-height: 38;
        padding: 1 2;
    }

    #file-list-container {
        width: 1fr;
        height: 1fr;
        border-right: solid #2d2d44;
        padding-right: 1;
    }

    #preview-container {
        width: 1fr;
        height: 1fr;
        align: center middle;
        padding-left: 1;
    }

    #path-label {
        color: #94a3b8;
        height: 1;
        margin-bottom: 1;
        text-overflow: ellipsis;
    }

    #file-option-list {
        height: 1fr;
        background: #0f0f14;
        border: solid #2d2d44;
    }

    /* Override ImagePreviewWidget size specifically for File Selector */
    FileSelectorModal ImagePreviewWidget {
        width: 1fr;
        height: 1fr;
        border: solid #2d2d44;
        background: #0a0a12;
    }
    """

    BINDINGS = [
        ("backspace", "parent_dir", "Parent Directory"),
        ("space", "open_system_viewer", "Open Image"),
        ("escape", "cancel", "Cancel"),
    ]

    def __init__(self, start_dir: Optional[Path] = None, **kw) -> None:
        super().__init__(**kw)
        # Default to user home or current directory
        self.current_dir = start_dir or Path.home()
        if not self.current_dir.exists():
            self.current_dir = Path(".")
        self.current_dir = self.current_dir.resolve()

    def compose(self) -> ComposeResult:
        with Container(id="file-selector-box"):
            yield Label("📁 Select Image File", classes="modal-title")
            yield Label(str(self.current_dir), id="path-label")
            
            with Horizontal():
                # Left Panel: File list
                with Vertical(id="file-list-container"):
                    yield OptionList(id="file-option-list")
                
                # Right Panel: Large Preview
                with Vertical(id="preview-container"):
                    yield ImagePreviewWidget(id="selector-preview")
            
            yield Rule()
            with Horizontal():
                yield Button("Select", variant="primary", id="btn-select")
                yield Button("Cancel", id="btn-cancel")
                yield Label("  [Backspace] Up  [Esc] Cancel", classes="setting-label", markup=False)

    def on_mount(self) -> None:
        self._populate_list()
        self.query_one("#file-option-list", OptionList).focus()

    def _populate_list(self) -> None:
        """Read current directory and populate OptionList."""
        opt_list = self.query_one("#file-option-list", OptionList)
        opt_list.clear_options()

        self.query_one("#path-label", Label).update(str(self.current_dir))

        # Add parent folder option ".." if not at root
        if self.current_dir.parent != self.current_dir:
            opt_list.add_option(Option("📁 ..", id=".."))

        try:
            # Sort directories first, then images
            dirs = []
            files = []
            for entry in self.current_dir.iterdir():
                try:
                    if entry.is_dir():
                        dirs.append(entry.name)
                    elif entry.is_file() and entry.suffix.lower() in {
                        ".jpg", ".jpeg", ".png", ".bmp", ".webp"
                    }:
                        files.append(entry.name)
                except Exception:
                    pass

            dirs.sort(key=str.lower)
            files.sort(key=str.lower)

            for d in dirs:
                opt_list.add_option(Option(f"📁 {d}", id=f"dir:{d}"))
            for f in files:
                opt_list.add_option(Option(f"🖼 {f}", id=f"file:{f}"))

        except Exception as exc:
            opt_list.add_option(Option(f"Error reading directory: {exc}", disabled=True))

        # Trigger selection update for the first item
        self._update_preview()

    def _update_preview(self) -> None:
        """Update the preview widget based on highlighted OptionList item."""
        opt_list = self.query_one("#file-option-list", OptionList)
        preview = self.query_one("#selector-preview", ImagePreviewWidget)

        if opt_list.highlighted is None or opt_list.option_count == 0:
            preview.update_image("")
            return

        option = opt_list.get_option_at_index(opt_list.highlighted)
        opt_id = str(option.id)

        if opt_id.startswith("file:"):
            fname = opt_id[5:]
            fpath = self.current_dir / fname
            # Larger dimensions for file browser preview: 30 columns x 13 rows
            # Override update_image in custom layout if needed. We update with the path.
            preview.update_image(str(fpath))
        elif opt_id.startswith("dir:"):
            preview.update("[dim]Folder[/dim]")
        elif opt_id == "..":
            preview.update("[dim]Parent Folder[/dim]")
        else:
            preview.update("")

    # ------------------------------------------------------------------
    # Actions & Events
    # ------------------------------------------------------------------

    @on(OptionList.OptionHighlighted)
    def on_highlighted(self) -> None:
        self._update_preview()

    @on(OptionList.OptionSelected)
    def on_selected(self, event: OptionList.OptionSelected) -> None:
        opt_id = str(event.option.id)

        if opt_id == "..":
            self.action_parent_dir()
        elif opt_id.startswith("dir:"):
            dname = opt_id[4:]
            self.current_dir = (self.current_dir / dname).resolve()
            self._populate_list()
        elif opt_id.startswith("file:"):
            fname = opt_id[5:]
            self.dismiss(str(self.current_dir / fname))

    def action_parent_dir(self) -> None:
        """Move up to parent directory."""
        if self.current_dir.parent != self.current_dir:
            self.current_dir = self.current_dir.parent.resolve()
            self._populate_list()

    def action_open_system_viewer(self) -> None:
        """Open the currently highlighted file in the default system viewer."""
        opt_list = self.query_one("#file-option-list", OptionList)
        if opt_list.highlighted is None or opt_list.option_count == 0:
            return

        option = opt_list.get_option_at_index(opt_list.highlighted)
        opt_id = str(option.id)

        if opt_id.startswith("file:"):
            fname = opt_id[5:]
            fpath = self.current_dir / fname
            if fpath.exists():
                try:
                    os.startfile(str(fpath))
                except Exception as e:
                    self.app.notify(f"Could not open image: {e}", severity="error")

    @on(Button.Pressed, "#btn-select")
    def select_highlighted(self) -> None:
        opt_list = self.query_one("#file-option-list", OptionList)
        if opt_list.highlighted is not None:
            option = opt_list.get_option_at_index(opt_list.highlighted)
            opt_id = str(option.id)
            if opt_id.startswith("file:"):
                fname = opt_id[5:]
                self.dismiss(str(self.current_dir / fname))
                return
        self.app.notify("Select an image file first", severity="warning")

    @on(Button.Pressed, "#btn-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)

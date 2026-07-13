from __future__ import annotations

import logging
from unittest.mock import MagicMock
import pytest
from rich.text import Text
from textual.widgets import RichLog


def test_rich_log_write_redirects_to_logger():
    """Verify that writing to RichLog automatically logs the clean text to the file logger."""
    # 1. Arrange: Mock the TUI logger
    tui_logger = logging.getLogger("facevault.tui")
    original_info = tui_logger.info
    tui_logger.info = MagicMock()

    try:
        # Import app to trigger monkeypatching (if not already triggered)
        import facevault.tui.app  # noqa: F401

        # Create a mock RichLog
        log_widget = RichLog(id="my-test-log")
        
        # 2. Act: Write markup content
        log_widget.write("[bold red]Critical Error[/bold red]: Database locked!")

        # 3. Assert: Check if plain text was logged with the widget ID prefix
        tui_logger.info.assert_called_once_with("[my-test-log] Critical Error: Database locked!")

    finally:
        # Restore original logger method
        tui_logger.info = original_info

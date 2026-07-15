"""Focused tests for application configuration defaults."""

from types import SimpleNamespace

from facevault.config import Config, DEFAULTS


class _Session:
    def __init__(self, rows=None):
        self.rows = dict(rows or {})

    def get(self, _model, key):
        return self.rows.get(key)

    def add(self, row):
        self.rows[row.key] = row

    def commit(self):
        pass


def test_scan_depth_defaults_to_all_for_fresh_config():
    config = Config(_Session())

    assert DEFAULTS["scan_depth"] == "all"
    assert config.scan_depth == "all"


def test_scan_depth_preserves_explicit_value():
    config = Config(_Session({"scan_depth": SimpleNamespace(value="0")}))

    assert config.scan_depth == "0"

"""Focused tests for application configuration defaults."""

from types import SimpleNamespace

import pytest

from facevault.config import Config, DEFAULTS, validate_setting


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


@pytest.mark.parametrize("key, value", [
    ("refine_trigger_count", "200"),
    ("person_merge_threshold", "0.32"),
    ("k_factor", "0.5"),
    ("review_margin", "0.08"),
    ("gpu_execution", "true"),
    ("max_history", "50"),
    ("scan_delay_secs", "2"),
])
def test_removed_settings_are_not_accepted_by_the_backend(key, value):
    with pytest.raises(ValueError, match="Unsupported setting"):
        validate_setting(key, value)

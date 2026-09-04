import os

import pytest
from facevault.db import database
from facevault import config
from facevault.db.models import AppConfig


@pytest.fixture(autouse=True)
def isolate_output_dir(tmp_path, monkeypatch):
    monkeypatch.setitem(config.DEFAULTS, "output_dir", str(tmp_path / "library"))


@pytest.fixture
def session(tmp_path):
    database.init_db(tmp_path / "test.db")
    value = database.get_session()
    value.add(AppConfig(key="output_dir", value=str(tmp_path / "library")))
    value.commit()
    yield value
    value.close()

@pytest.fixture(autouse=True)
def cleanup_database_engines():
    """Ensure that any initialized database engine in the module is disposed after every test."""
    yield
    if database._engine is not None:
        try:
            database._engine.dispose()
            database._engine = None
            database._SessionFactory = None
        except Exception:
            pass


@pytest.fixture
def http_server():
    """A hermetic HTTP transport server with no real business library."""
    from facevault.service.http_server import serve_http

    server = serve_http(object(), "test-launch-token", os.getpid())
    try:
        yield server
    finally:
        server.shutdown()
        server.wait_closed(timeout=2)

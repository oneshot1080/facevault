import pytest
from facevault.db import database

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

import pytest


@pytest.fixture(autouse=True)
def disable_database_output_by_default(monkeypatch):
    monkeypatch.delenv('DATABASE_URL', raising=False)

"""Shared test fixtures."""

import os
import pytest

from app.db.database import init_db
from app.config import settings


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    """
    Point the DB at a throwaway file for every test.
    Also calls init_db() so all tables exist before the test runs.
    """
    db_path = str(tmp_path / "test.db")
    monkeypatch.setattr(settings, "database_path", db_path)
    init_db()
    yield

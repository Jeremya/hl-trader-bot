"""Shared pytest fixtures and helpers for the test suite."""

import os
from datetime import datetime, timedelta, timezone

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


def _seed_features(conn, symbol: str, regime: str, n: int = 3,
                   base_time: datetime | None = None) -> None:
    """Insert n market_features rows for symbol with the given regime.

    Rows are staggered 1 second apart ending at now(), so the n most-recent
    rows for this symbol all show `regime`. Uses strftime format
    "YYYY-MM-DD HH:MM:SS" to match DEFAULT CURRENT_TIMESTAMP in production.

    MUST be called inside `with get_db() as conn:` so the rows commit before
    _regime_persists() opens its own connection and queries them.

    Args:
        base_time: Optional anchor for the newest row's timestamp. Defaults to
                   datetime.now(timezone.utc) when not provided.
    """
    now = base_time if base_time is not None else datetime.now(timezone.utc)
    for i in range(n):
        ts = (now - timedelta(seconds=n - 1 - i)).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "INSERT INTO market_features (symbol, regime, captured_at)"
            " VALUES (?, ?, ?)",
            (symbol, regime, ts),
        )

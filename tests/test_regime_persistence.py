"""Tests for _regime_persists() and the run_strategy() persistence gate."""
import pytest
from datetime import datetime, timedelta, timezone

from app.db.models import MarketFeatures
from conftest import _seed_features


# ---------------------------------------------------------------------------
# Unit tests for _regime_persists()
# ---------------------------------------------------------------------------

def test_persists_returns_true(tmp_path, monkeypatch):
    """3 rows, all trending_bull → True."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import _regime_persists

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull", 3)

    assert _regime_persists("BTC", "trending_bull") is True


def test_persists_returns_false_mixed(tmp_path, monkeypatch):
    """Middle row is a different regime → False."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import _regime_persists

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    now = datetime.now(timezone.utc)
    # Rows oldest→newest: trending_bull, range_bound, trending_bull
    # ORDER BY DESC → newest first: [trending_bull, range_bound, trending_bull]
    # Not all same → False
    rows = [
        ("trending_bull", now - timedelta(seconds=2)),
        ("range_bound",   now - timedelta(seconds=1)),
        ("trending_bull", now),
    ]
    with get_db() as conn:
        for regime, ts in rows:
            conn.execute(
                "INSERT INTO market_features (symbol, regime, captured_at)"
                " VALUES (?, ?, ?)",
                ("BTC", regime, ts.strftime("%Y-%m-%d %H:%M:%S")),
            )

    assert _regime_persists("BTC", "trending_bull") is False


def test_persists_returns_false_insufficient_rows(tmp_path, monkeypatch):
    """Only 2 rows even though both match → False (need 3)."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import _regime_persists

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull", 2)

    assert _regime_persists("BTC", "trending_bull") is False


def test_persists_returns_false_no_rows(tmp_path, monkeypatch):
    """Empty market_features for symbol → False."""
    from app.db.database import init_db
    from app.config import settings
    from app.strategy.engine import _regime_persists

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    assert _regime_persists("BTC", "trending_bull") is False


def test_persists_uses_most_recent_n_rows(tmp_path, monkeypatch):
    """5 rows in DB: oldest 2 are range_bound, newest 3 are trending_bull → True."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import _regime_persists

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    now = datetime.now(timezone.utc)
    rows = [
        ("range_bound",   now - timedelta(seconds=4)),
        ("range_bound",   now - timedelta(seconds=3)),
        ("trending_bull", now - timedelta(seconds=2)),
        ("trending_bull", now - timedelta(seconds=1)),
        ("trending_bull", now),
    ]
    with get_db() as conn:
        for regime, ts in rows:
            conn.execute(
                "INSERT INTO market_features (symbol, regime, captured_at)"
                " VALUES (?, ?, ?)",
                ("BTC", regime, ts.strftime("%Y-%m-%d %H:%M:%S")),
            )

    assert _regime_persists("BTC", "trending_bull") is True


def test_persists_different_symbol_ignored(tmp_path, monkeypatch):
    """3 ETH rows exist but BTC has none → False for BTC."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import _regime_persists

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    with get_db() as conn:
        _seed_features(conn, "ETH", "trending_bull", 3)

    assert _regime_persists("BTC", "trending_bull") is False

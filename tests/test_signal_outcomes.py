"""Tests for signal outcome tracking — DB layer."""
import sqlite3
import pytest
from app.db.database import get_db, init_db


def test_price_at_signal_column_exists():
    """signals table must have price_at_signal column after init_db."""
    with get_db() as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(signals)").fetchall()}
    assert "price_at_signal" in cols


def test_signal_outcomes_table_exists():
    """signal_outcomes table must exist after init_db."""
    with get_db() as conn:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
    assert "signal_outcomes" in tables


def test_signal_outcomes_horizon_check_constraint():
    """signal_outcomes.horizon must only accept '1h', '4h', '24h'."""
    with get_db() as conn:
        # Insert a valid signal first
        conn.execute(
            "INSERT INTO signals (symbol, direction, confidence, reasoning, status) "
            "VALUES ('BTC', 'long', 60.0, 'test', 'executed')"
        )
        sig_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # Valid horizon should succeed
        conn.execute(
            "INSERT INTO signal_outcomes (signal_id, horizon, price_at_check, pct_move, direction_correct) "
            "VALUES (?, '1h', 100.0, 0.01, 1)", (sig_id,)
        )

        # Invalid horizon should fail
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO signal_outcomes (signal_id, horizon, price_at_check, pct_move, direction_correct) "
                "VALUES (?, 'bad', 100.0, 0.01, 1)", (sig_id,)
            )


def test_signal_outcomes_unique_per_horizon():
    """Inserting duplicate (signal_id, horizon) must be ignored with INSERT OR IGNORE."""
    with get_db() as conn:
        conn.execute(
            "INSERT INTO signals (symbol, direction, confidence, reasoning, status) "
            "VALUES ('BTC', 'long', 60.0, 'test', 'executed')"
        )
        sig_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO signal_outcomes (signal_id, horizon, price_at_check, pct_move, direction_correct) "
            "VALUES (?, '1h', 100.0, 0.01, 1)", (sig_id,)
        )
        # INSERT OR IGNORE should not raise
        conn.execute(
            "INSERT OR IGNORE INTO signal_outcomes (signal_id, horizon, price_at_check, pct_move, direction_correct) "
            "VALUES (?, '1h', 110.0, 0.10, 1)", (sig_id,)
        )
        count = conn.execute(
            "SELECT COUNT(*) FROM signal_outcomes WHERE signal_id = ? AND horizon = '1h'",
            (sig_id,)
        ).fetchone()[0]
    assert count == 1  # second insert was ignored


def test_foreign_key_enforcement():
    """signal_outcomes must not allow orphan signal_id when FK pragma is on."""
    with get_db() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO signal_outcomes (signal_id, horizon, price_at_check, pct_move, direction_correct) "
                "VALUES (99999, '1h', 100.0, 0.01, 1)"
            )


def test_signal_outcome_model():
    """SignalOutcome model instantiates correctly."""
    from app.db.models import SignalOutcome
    outcome = SignalOutcome(
        signal_id=1,
        horizon="1h",
        price_at_check=105.0,
        pct_move=0.05,
        direction_correct=1,
    )
    assert outcome.signal_id == 1
    assert outcome.horizon == "1h"
    assert outcome.pct_move == 0.05


def test_save_signal_persists_price_at_signal(tmp_path, monkeypatch):
    """save_signal(signal, price=105.0) stores price_at_signal in the DB."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import run_strategy, save_signal
    from app.db.models import MarketFeatures
    from datetime import datetime, timezone

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    features = MarketFeatures(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=4.0,
        taker_buy_ratio_1h=0.65,
        funding_rate=0.0002,
    )
    from app.strategy import engine as eng
    eng._last_signal_time.clear()
    signal = run_strategy(features)
    assert signal is not None

    sig_id = save_signal(signal, price=105.0)

    with get_db() as conn:
        row = conn.execute(
            "SELECT price_at_signal FROM signals WHERE id = ?", (sig_id,)
        ).fetchone()
    assert row["price_at_signal"] == 105.0


def test_save_signal_price_defaults_to_none(tmp_path, monkeypatch):
    """save_signal(signal) without price stores NULL price_at_signal."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import run_strategy, save_signal
    from app.db.models import MarketFeatures
    from datetime import datetime, timezone

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    features = MarketFeatures(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=4.0,
        taker_buy_ratio_1h=0.65,
        funding_rate=0.0002,
    )
    from app.strategy import engine as eng
    eng._last_signal_time.clear()
    signal = run_strategy(features)
    assert signal is not None

    sig_id = save_signal(signal)  # no price

    with get_db() as conn:
        row = conn.execute(
            "SELECT price_at_signal FROM signals WHERE id = ?", (sig_id,)
        ).fetchone()
    assert row["price_at_signal"] is None


def _insert_signal(conn, symbol="BTC", direction="long", status="executed",
                   price_at_signal=100.0, hours_ago=2.0):
    """Helper: insert a signal with a backdated created_at.

    Use SQLite's datetime format "YYYY-MM-DD HH:MM:SS" (no T, no timezone) to
    match the format that DEFAULT CURRENT_TIMESTAMP produces in production.
    The outcome-check query uses string comparison, so format must be consistent.
    """
    from datetime import datetime, timedelta, timezone
    created = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "INSERT INTO signals (symbol, direction, confidence, reasoning, strategy_type, "
        "regime, status, price_at_signal, created_at) VALUES (?, ?, 60.0, 'test', "
        "'trend', 'trending_bull', ?, ?, ?)",
        (symbol, direction, status, price_at_signal, created)
    )
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_check_signal_outcomes_records_1h_after_elapsed():
    """1h outcome is recorded after 2 hours have passed."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        sig_id = _insert_signal(conn, hours_ago=2.0, price_at_signal=100.0)

    _check_signal_outcomes("BTC", current_price=105.0)

    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM signal_outcomes WHERE signal_id = ? AND horizon = '1h'",
            (sig_id,)
        ).fetchone()

    assert row is not None
    assert abs(row["pct_move"] - 0.05) < 0.0001
    assert row["direction_correct"] == 1  # long, price went up


def test_check_signal_outcomes_correct_for_short():
    """Short signal with price decrease is direction_correct=1."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        sig_id = _insert_signal(conn, direction="short", hours_ago=2.0, price_at_signal=100.0)

    _check_signal_outcomes("BTC", current_price=95.0)

    with get_db() as conn:
        row = conn.execute(
            "SELECT direction_correct FROM signal_outcomes WHERE signal_id = ? AND horizon = '1h'",
            (sig_id,)
        ).fetchone()

    assert row["direction_correct"] == 1  # short, price went down ✓


def test_check_signal_outcomes_wrong_direction():
    """Long signal with price decrease is direction_correct=0."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        sig_id = _insert_signal(conn, direction="long", hours_ago=2.0, price_at_signal=100.0)

    _check_signal_outcomes("BTC", current_price=95.0)

    with get_db() as conn:
        row = conn.execute(
            "SELECT direction_correct FROM signal_outcomes WHERE signal_id = ? AND horizon = '1h'",
            (sig_id,)
        ).fetchone()

    assert row["direction_correct"] == 0


def test_check_signal_outcomes_no_duplicate_on_repeat_call():
    """Calling _check_signal_outcomes twice does not create duplicate rows."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        _insert_signal(conn, hours_ago=2.0)

    _check_signal_outcomes("BTC", current_price=105.0)
    _check_signal_outcomes("BTC", current_price=106.0)  # second call

    with get_db() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM signal_outcomes WHERE horizon = '1h'"
        ).fetchone()[0]
    assert count == 1


def test_check_signal_outcomes_skips_null_price_at_signal():
    """Signals with NULL price_at_signal are never checked."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        _insert_signal(conn, hours_ago=2.0, price_at_signal=None)

    _check_signal_outcomes("BTC", current_price=105.0)

    with get_db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM signal_outcomes").fetchone()[0]
    assert count == 0


def test_check_signal_outcomes_skips_non_acted_on_signals():
    """Rejected/blocked/new signals are not checked."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        for status in ("new", "rejected", "blocked", "failed"):
            _insert_signal(conn, hours_ago=2.0, status=status)

    _check_signal_outcomes("BTC", current_price=105.0)

    with get_db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM signal_outcomes").fetchone()[0]
    assert count == 0


def test_check_signal_outcomes_only_past_horizon():
    """A signal created 30 minutes ago does not get a 1h outcome yet."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        _insert_signal(conn, hours_ago=0.5, price_at_signal=100.0)

    _check_signal_outcomes("BTC", current_price=105.0)

    with get_db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM signal_outcomes").fetchone()[0]
    assert count == 0

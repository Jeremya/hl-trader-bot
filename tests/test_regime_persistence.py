"""Tests for _regime_persists() and the run_strategy() persistence gate."""
from datetime import datetime, timedelta, timezone

from app.db.models import MarketFeatures
from conftest import _seed_features


# ---------------------------------------------------------------------------
# Unit tests for _regime_persists()
# ---------------------------------------------------------------------------

def test_persists_returns_true():
    """3 rows, all trending_bull → True."""
    from app.db.database import get_db
    from app.strategy.engine import _regime_persists

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull", 3)

    assert _regime_persists("BTC", "trending_bull") is True


def test_persists_returns_false_mixed():
    """Middle row is a different regime → False."""
    from app.db.database import get_db
    from app.strategy.engine import _regime_persists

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


def test_persists_returns_false_insufficient_rows():
    """Only 2 rows even though both match → False (need 3)."""
    from app.db.database import get_db
    from app.strategy.engine import _regime_persists

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull", 2)

    assert _regime_persists("BTC", "trending_bull") is False


def test_persists_returns_false_no_rows():
    """Empty market_features for symbol → False."""
    from app.strategy.engine import _regime_persists

    assert _regime_persists("BTC", "trending_bull") is False


def test_persists_uses_most_recent_n_rows():
    """5 rows in DB: oldest 2 are range_bound, newest 3 are trending_bull → True."""
    from app.db.database import get_db
    from app.strategy.engine import _regime_persists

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


def test_persists_different_symbol_ignored():
    """3 ETH rows exist but BTC has none → False for BTC."""
    from app.db.database import get_db
    from app.strategy.engine import _regime_persists

    with get_db() as conn:
        _seed_features(conn, "ETH", "trending_bull", 3)

    assert _regime_persists("BTC", "trending_bull") is False


# ---------------------------------------------------------------------------
# Integration tests: persistence gate inside run_strategy()
# ---------------------------------------------------------------------------

def bull_features(symbol: str = "BTC") -> MarketFeatures:
    """Features that produce a trending_bull regime and a high-confidence signal."""
    return MarketFeatures(
        symbol=symbol,
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=4.0,
        taker_buy_ratio_1h=0.65,
        funding_rate=0.0002,
    )


def test_signal_blocked_when_regime_not_persisted():
    """Only 2 trending_bull rows → gate blocks signal."""
    from app.db.database import get_db
    from app.strategy import engine as eng

    eng._last_signal_time.clear()

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull", 2)  # 1 short of required

    assert eng.run_strategy(bull_features("BTC")) is None


def test_signal_fires_when_regime_persists():
    """3 trending_bull rows → gate passes, signal fires."""
    from app.db.database import get_db
    from app.strategy import engine as eng

    eng._last_signal_time.clear()

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull", 3)

    signal = eng.run_strategy(bull_features("BTC"))
    assert signal is not None
    assert signal.direction == "long"


def test_squeeze_flush_signal_blocked_when_not_persisted():
    """squeeze_flush regime also requires persistence — only 1 row → blocked."""
    from app.db.database import get_db
    from app.strategy import engine as eng

    eng._last_signal_time.clear()

    with get_db() as conn:
        _seed_features(conn, "BTC", "squeeze_flush", 1)

    # squeeze_flush features: high OI drop + liquidation spike (reversal signal path)
    features = MarketFeatures(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=-8.0,
        taker_buy_ratio_1h=0.72,
        long_liq_1h_usd=2_500_000,
        funding_rate=0.0,
    )
    assert eng.run_strategy(features) is None


def test_trending_bear_signal_blocked_when_not_persisted():
    """trending_bear is in ACTIONABLE_REGIMES — only 2 rows → blocked."""
    from app.db.database import get_db
    from app.strategy import engine as eng

    eng._last_signal_time.clear()

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bear", 2)

    bear = MarketFeatures(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=4.0,
        taker_buy_ratio_1h=0.35,
        funding_rate=-0.0002,
    )
    assert eng.run_strategy(bear) is None


def test_flat_features_return_none_regardless_of_gate():
    """Flat features (range_bound regime) produce no signal.

    This tests scoring behavior, not gate bypass — the gate is not reached for
    non-actionable regimes. range_bound is not in ACTIONABLE_REGIMES, so the
    persistence check is skipped entirely. The None result here comes from the
    scoring modules finding nothing to score, not from the gate blocking.
    """
    from app.strategy import engine as eng

    eng._last_signal_time.clear()

    flat = MarketFeatures(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=0.2,
        taker_buy_ratio_1h=0.51,
    )
    assert eng.run_strategy(flat) is None

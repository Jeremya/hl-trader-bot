"""Tests for the strategy engine (run_strategy, cooldown, persistence)."""
import pytest
from datetime import datetime, timezone
from app.db.models import MarketFeatures
from app.strategy import engine as eng
from conftest import _seed_features


def reset_cooldown():
    eng._last_signal_time.clear()


def bull_features(symbol="BTC") -> MarketFeatures:
    """Features that should produce a trending_bull signal."""
    return MarketFeatures(
        symbol=symbol,
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=4.0,
        taker_buy_ratio_1h=0.65,
        funding_rate=0.0002,  # healthy: below FUNDING_OVERCROWDED (0.0015) and FUNDING_CONFIRM_MAX (0.0005)
    )


def bear_features(symbol="BTC") -> MarketFeatures:
    """Features that should produce a trending_bear signal."""
    return MarketFeatures(
        symbol=symbol,
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=4.0,
        taker_buy_ratio_1h=0.35,
        funding_rate=-0.0002,  # healthy negative: below overcrowded threshold
    )


def flat_features(symbol="BTC") -> MarketFeatures:
    """Features that should produce no signal."""
    return MarketFeatures(
        symbol=symbol,
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=0.2,
        taker_buy_ratio_1h=0.51,
    )


def test_run_strategy_returns_signal_for_strong_bull():
    reset_cooldown()
    from app.db.database import get_db
    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull")
    signal = eng.run_strategy(bull_features())
    assert signal is not None
    assert signal.direction == "long"
    assert signal.strategy_type == "trend"


def test_run_strategy_returns_none_for_flat_market():
    reset_cooldown()
    assert eng.run_strategy(flat_features()) is None


def test_no_signal_when_simulated_order_exists():
    """No alert should fire if a dry-run order is already open for the symbol."""
    reset_cooldown()
    from app.db.database import get_db
    with get_db() as conn:
        conn.execute(
            "INSERT INTO orders (symbol, side, size, mode, status) VALUES (?, ?, ?, ?, ?)",
            ("BTC", "buy", 1.0, "dry_run", "simulated"),
        )
        # BTC hits _has_open_position() before the gate — no seeding needed for BTC.
        # ETH must reach the gate and pass it.
        _seed_features(conn, "ETH", "trending_bull")
    assert eng.run_strategy(bull_features("BTC")) is None
    # Other symbols must still fire
    assert eng.run_strategy(bull_features("ETH")) is not None


def test_cooldown_suppresses_repeat():
    reset_cooldown()
    from app.db.database import get_db
    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull")
    r1 = eng.run_strategy(bull_features())
    assert r1 is not None
    # No re-seeding: same 3 rows still in DB, gate still passes.
    # r2 is blocked by cooldown, not the gate.
    r2 = eng.run_strategy(bull_features())
    assert r2 is None


def test_cooldown_is_per_symbol():
    reset_cooldown()
    from app.db.database import get_db
    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull")
        _seed_features(conn, "ETH", "trending_bull")
    r_btc = eng.run_strategy(bull_features("BTC"))
    assert r_btc is not None
    r_eth = eng.run_strategy(bull_features("ETH"))
    assert r_eth is not None


def test_cooldown_allows_opposite_direction_same_symbol():
    reset_cooldown()
    from datetime import datetime, timedelta, timezone
    from app.db.database import get_db

    # Anchor bull rows 10 seconds in the past so bear rows (seeded at now())
    # are always strictly newer — no wall-clock sleep required.
    bull_base = datetime.now(timezone.utc) - timedelta(seconds=10)
    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull", base_time=bull_base)
    long_signal = eng.run_strategy(bull_features("BTC"))
    assert long_signal is not None

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bear")
    short_signal = eng.run_strategy(bear_features("BTC"))
    assert short_signal is not None
    assert short_signal.direction == "short"


def test_degraded_mode_fires_with_4h_oi_and_funding_only():
    """Simulate what we actually get from CoinGlass: funding + 4h OI, nothing else."""
    reset_cooldown()
    from app.db.database import get_db
    with get_db() as conn:
        _seed_features(conn, "ETH", "trending_bull")
    features = MarketFeatures(
        symbol="ETH",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=None,          # not available
        oi_change_4h_pct=6.0,           # strong 4h OI required in degraded mode
        taker_buy_ratio_1h=None,        # not available
        taker_buy_ratio_4h=0.60,        # 4h taker bias also available when 4h data is fetched
        funding_rate=0.0035,            # positive, above FUNDING_DEGRADED_MIN_ABS (0.002), within FUNDING_CONFIRM_MAX (0.01), below OVERCROWDED (0.012)
    )
    signal = eng.run_strategy(features)
    assert signal is not None
    assert signal.direction == "long"
    assert signal.strategy_type == "trend"
    assert "4h" in signal.reasoning


def test_degraded_mode_no_signal_when_4h_oi_too_low():
    """4h OI below threshold should stay range-bound even in degraded mode."""
    reset_cooldown()
    features = MarketFeatures(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=None,
        oi_change_4h_pct=1.6,           # below degraded 4h OI threshold (5.0%)
        taker_buy_ratio_1h=None,
        funding_rate=-0.002,
    )
    assert eng.run_strategy(features) is None


def test_save_and_retrieve_signal():
    reset_cooldown()
    from app.db.database import get_db

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull")

    signal = eng.run_strategy(bull_features())
    assert signal is not None
    sig_id = eng.save_signal(signal)
    assert sig_id > 0

    rows = eng.get_recent_signals(10)
    assert len(rows) == 1
    assert rows[0]["strategy_type"] == "trend"
    assert rows[0]["regime"] == "trending_bull"

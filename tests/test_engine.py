"""Tests for the strategy engine (run_strategy, cooldown, persistence)."""
import pytest
from datetime import datetime, timezone
from app.db.models import MarketFeatures
from app.strategy import engine as eng


def reset_cooldown():
    eng._last_signal_time.clear()


def bull_features(symbol="BTC") -> MarketFeatures:
    """Features that should produce a trending_bull signal."""
    return MarketFeatures(
        symbol=symbol,
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=4.0,
        taker_buy_ratio_1h=0.65,
        funding_rate=0.003,
    )


def bear_features(symbol="BTC") -> MarketFeatures:
    """Features that should produce a trending_bear signal."""
    return MarketFeatures(
        symbol=symbol,
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=4.0,
        taker_buy_ratio_1h=0.35,
        funding_rate=-0.003,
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
    assert eng.run_strategy(bull_features("BTC")) is None
    # Other symbols must still fire
    assert eng.run_strategy(bull_features("ETH")) is not None


def test_cooldown_suppresses_repeat():
    reset_cooldown()
    r1 = eng.run_strategy(bull_features())
    assert r1 is not None
    r2 = eng.run_strategy(bull_features())
    assert r2 is None


def test_cooldown_is_per_symbol():
    reset_cooldown()
    r_btc = eng.run_strategy(bull_features("BTC"))
    assert r_btc is not None
    r_eth = eng.run_strategy(bull_features("ETH"))
    assert r_eth is not None


def test_cooldown_allows_opposite_direction_same_symbol():
    reset_cooldown()
    long_signal = eng.run_strategy(bull_features("BTC"))
    assert long_signal is not None

    short_signal = eng.run_strategy(bear_features("BTC"))
    assert short_signal is not None
    assert short_signal.direction == "short"


def test_degraded_mode_fires_with_4h_oi_and_funding_only():
    """Simulate what we actually get from CoinGlass: funding + 4h OI, nothing else."""
    reset_cooldown()
    features = MarketFeatures(
        symbol="ETH",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=None,          # not available
        oi_change_4h_pct=3.4,           # available and above 2.5% threshold
        taker_buy_ratio_1h=None,        # not available
        taker_buy_ratio_4h=None,        # not available
        funding_rate=0.0035,            # positive → long bias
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
        oi_change_4h_pct=1.6,           # below OI_TREND_MIN_PCT_4H=2.5%
        taker_buy_ratio_1h=None,
        funding_rate=-0.002,
    )
    assert eng.run_strategy(features) is None


def test_save_and_retrieve_signal(tmp_path, monkeypatch):
    from app.db.database import init_db
    from app.config import settings
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()
    reset_cooldown()

    signal = eng.run_strategy(bull_features())
    assert signal is not None
    sig_id = eng.save_signal(signal)
    assert sig_id > 0

    rows = eng.get_recent_signals(10)
    assert len(rows) == 1
    assert rows[0]["strategy_type"] == "trend"
    assert rows[0]["regime"] == "trending_bull"

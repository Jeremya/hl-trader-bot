"""Tests for the regime classifier."""
import pytest
from app.db.models import MarketFeatures
from app.strategy.regime import Regime, classify_regime
from datetime import datetime, timezone

def features(**kwargs) -> MarketFeatures:
    defaults = dict(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=2.0,
        taker_buy_ratio_1h=0.55,
    )
    defaults.update(kwargs)
    return MarketFeatures(**defaults)


def test_no_trade_stale():
    result = classify_regime(features(is_stale=True))
    assert result.regime == Regime.NO_TRADE


def test_no_trade_missing_data():
    result = classify_regime(features(oi_change_1h_pct=None, taker_buy_ratio_1h=None))
    assert result.regime == Regime.NO_TRADE


def test_overcrowded_positive_funding():
    result = classify_regime(features(funding_rate=0.02))
    assert result.regime == Regime.OVERCROWDED


def test_overcrowded_negative_funding():
    result = classify_regime(features(funding_rate=-0.02))
    assert result.regime == Regime.OVERCROWDED


def test_trending_bull():
    result = classify_regime(features(oi_change_1h_pct=2.0, taker_buy_ratio_1h=0.60))
    assert result.regime == Regime.TRENDING_BULL


def test_trending_bear():
    result = classify_regime(features(oi_change_1h_pct=2.0, taker_buy_ratio_1h=0.40))
    assert result.regime == Regime.TRENDING_BEAR


def test_range_bound_low_oi():
    result = classify_regime(features(oi_change_1h_pct=0.3, taker_buy_ratio_1h=0.51))
    assert result.regime == Regime.RANGE_BOUND


def test_squeeze_flush():
    result = classify_regime(features(
        long_liq_1h_usd=4_000_000,
        short_liq_1h_usd=500_000,
        oi_change_1h_pct=-3.0,
    ))
    assert result.regime == Regime.SQUEEZE_FLUSH


def test_flush_without_oi_collapse_is_not_flush():
    """Large liq but OI still growing = not confirmed flush."""
    result = classify_regime(features(
        long_liq_1h_usd=4_000_000,
        short_liq_1h_usd=500_000,
        oi_change_1h_pct=1.5,   # growing, not collapsing
    ))
    assert result.regime != Regime.SQUEEZE_FLUSH


def test_squeeze_flush_takes_priority_over_overcrowded():
    result = classify_regime(features(
        funding_rate=0.02,
        long_liq_1h_usd=4_000_000,
        short_liq_1h_usd=500_000,
        oi_change_1h_pct=-3.0,
    ))
    assert result.regime == Regime.SQUEEZE_FLUSH

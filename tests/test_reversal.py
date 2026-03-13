"""Tests for the reversal strategy module."""
import pytest
from datetime import datetime, timezone
from app.db.models import MarketFeatures
from app.strategy.regime import Regime, RegimeResult
from app.strategy.reversal import score_reversal, MIN_REVERSAL_CONFIDENCE


def squeeze_regime() -> RegimeResult:
    return RegimeResult(
        Regime.SQUEEZE_FLUSH,
        ["Liquidation burst $4.0M (long liq dominant)", "OI contracting -3.0%"]
    )


def features(**kwargs) -> MarketFeatures:
    defaults = dict(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        long_liq_1h_usd=6_000_000,
        short_liq_1h_usd=500_000,
        oi_change_1h_pct=-4.5,
        taker_buy_ratio_1h=0.55,
        funding_rate=0.008,
    )
    defaults.update(kwargs)
    return MarketFeatures(**defaults)


def test_reversal_only_fires_in_squeeze_flush():
    f = features()
    assert score_reversal(f, RegimeResult(Regime.TRENDING_BULL, [])) is None
    assert score_reversal(f, RegimeResult(Regime.RANGE_BOUND, [])) is None


def test_reversal_blocked_without_liq_data():
    f = features(long_liq_1h_usd=None, short_liq_1h_usd=None)
    assert score_reversal(f, squeeze_regime()) is None


def test_reversal_blocked_if_oi_still_growing():
    f = features(oi_change_1h_pct=1.5)   # OI growing = flush not confirmed
    assert score_reversal(f, squeeze_regime()) is None


def test_reversal_blocked_if_liq_too_small():
    f = features(long_liq_1h_usd=1_000_000, short_liq_1h_usd=200_000)
    assert score_reversal(f, squeeze_regime()) is None


def test_long_reversal_after_long_flush():
    result = score_reversal(features(), squeeze_regime())
    assert result is not None
    assert result.direction == "long"
    assert result.strategy_type == "reversal"
    assert result.confidence >= MIN_REVERSAL_CONFIDENCE


def test_short_reversal_after_short_flush():
    f = features(long_liq_1h_usd=300_000, short_liq_1h_usd=6_000_000, funding_rate=-0.008)
    result = score_reversal(f, squeeze_regime())
    assert result is not None
    assert result.direction == "short"


def test_confidence_capped_at_95():
    result = score_reversal(features(), squeeze_regime())
    assert result is not None
    assert result.confidence <= 95.0


def test_crowding_filter_can_drop_reversal_below_threshold():
    # direction=long (long_liq dominant), funding=0.015 (HIGH).
    # Scoring: moderate liq $4M (+25) + strong OI reset -5.0% (+25) + pre-flush crowding (+10) = 60.
    # Passes pre-filter (60 >= MIN_REVERSAL_CONFIDENCE=50).
    # Crowding filter: funding=0.015 > FUNDING_HIGH_MIN=0.012 → HIGH_PENALTY=-20 → 40 < 50 → None.
    f = features(
        long_liq_1h_usd=4_000_000,
        short_liq_1h_usd=500_000,
        oi_change_1h_pct=-5.0,
        taker_buy_ratio_1h=0.45,  # no absorption bonus
        funding_rate=0.015,       # highly crowded longs → HIGH_PENALTY -20 pts
    )
    result = score_reversal(f, squeeze_regime())
    assert result is None

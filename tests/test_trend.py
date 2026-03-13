"""Tests for the trend strategy module."""
import pytest
from datetime import datetime, timezone
from app.db.models import MarketFeatures
from app.strategy.regime import Regime, RegimeResult
from app.strategy.trend import score_trend, MIN_TREND_CONFIDENCE


def features(**kwargs) -> MarketFeatures:
    defaults = dict(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=3.5,
        taker_buy_ratio_1h=0.62,
        funding_rate=0.003,
    )
    defaults.update(kwargs)
    return MarketFeatures(**defaults)


def bull_regime() -> RegimeResult:
    return RegimeResult(Regime.TRENDING_BULL, ["OI expanding +2.0%", "Taker buyers 55%"])


def bear_regime() -> RegimeResult:
    return RegimeResult(Regime.TRENDING_BEAR, ["OI expanding +2.0%", "Taker sellers 55%"])


def range_regime() -> RegimeResult:
    return RegimeResult(Regime.RANGE_BOUND, ["No clear trend"])


def test_trend_only_fires_in_trend_regime():
    f = features()
    assert score_trend(f, range_regime()) is None
    assert score_trend(f, RegimeResult(Regime.NO_TRADE, [])) is None
    assert score_trend(f, RegimeResult(Regime.OVERCROWDED, [])) is None


def test_trend_bull_generates_long():
    result = score_trend(features(), bull_regime())
    assert result is not None
    assert result.direction == "long"
    assert result.strategy_type == "trend"
    assert result.regime == Regime.TRENDING_BULL.value


def test_trend_bear_generates_short():
    result = score_trend(features(taker_buy_ratio_1h=0.38, funding_rate=-0.003), bear_regime())
    assert result is not None
    assert result.direction == "short"


def test_insufficient_oi_momentum_no_signal():
    """OI barely growing + weak taker = below MIN_TREND_CONFIDENCE."""
    result = score_trend(features(oi_change_1h_pct=0.5, taker_buy_ratio_1h=0.51, oi_change_4h_pct=None), bull_regime())
    assert result is None


def test_confidence_capped_at_95():
    f = features(oi_change_1h_pct=10.0, oi_change_4h_pct=15.0, taker_buy_ratio_1h=0.75, taker_buy_ratio_4h=0.70)
    result = score_trend(f, bull_regime())
    assert result is not None
    assert result.confidence <= 95.0


def test_crowding_reduces_confidence_for_elevated_funding():
    """High funding should reduce confidence via crowding filter."""
    f_low  = features(funding_rate=0.003)
    f_high = features(funding_rate=0.011)   # above FUNDING_ELEVATED_MIN
    r_low  = score_trend(f_low,  bull_regime())
    r_high = score_trend(f_high, bull_regime())
    if r_low is not None and r_high is not None:
        assert r_low.confidence >= r_high.confidence

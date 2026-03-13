"""
Feature builder – converts raw MarketData into typed MarketFeatures
ready for the regime classifier and strategy modules.

Pure function with no IO.
"""

from datetime import datetime, timezone
from typing import Optional

from app.db.models import MarketData, MarketFeatures


def build_features(market_data: MarketData) -> MarketFeatures:
    """
    Convert a MarketData snapshot into MarketFeatures.
    Computes derived ratios. Degrades gracefully when fields are None.
    """
    f = MarketFeatures(
        symbol=market_data.symbol,
        timestamp=market_data.timestamp or datetime.now(timezone.utc),
        funding_rate=market_data.funding_rate,
        oi_usd=market_data.open_interest,
        oi_change_1h_pct=market_data.open_interest_change_pct,
        oi_change_4h_pct=market_data.oi_change_4h_pct,
        long_liq_1h_usd=market_data.long_liq_1h_usd,
        short_liq_1h_usd=market_data.short_liq_1h_usd,
        is_stale=market_data.is_stale,
        taker_buy_ratio_1h=_ratio(market_data.taker_buy_volume, market_data.taker_sell_volume),
        taker_buy_ratio_4h=_ratio(market_data.taker_buy_volume_4h, market_data.taker_sell_volume_4h),
    )
    return f


def _ratio(buy: Optional[float], sell: Optional[float]) -> Optional[float]:
    if buy is None or sell is None:
        return None
    total = buy + sell
    return buy / total if total > 0 else None

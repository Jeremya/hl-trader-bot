"""
Regime classifier – tags each symbol into a market regime using transparent rules.
No ML. Every decision includes human-readable reasons.
"""

import logging
from enum import Enum
from typing import List

from app.db.models import MarketFeatures

logger = logging.getLogger(__name__)

FUNDING_OVERCROWDED     = 0.015
LIQ_FLUSH_THRESHOLD_USD = 3_000_000
OI_COLLAPSE_PCT         = -2.0
OI_TREND_MIN_PCT        = 1.0    # 1h OI threshold
OI_TREND_MIN_PCT_4H     = 2.5    # 4h proxy threshold (higher bar for longer timeframe)
TAKER_BULL_MIN          = 0.52
TAKER_BEAR_MAX          = 0.48


class Regime(str, Enum):
    TRENDING_BULL  = "trending_bull"
    TRENDING_BEAR  = "trending_bear"
    RANGE_BOUND    = "range_bound"
    SQUEEZE_FLUSH  = "squeeze_flush"
    OVERCROWDED    = "overcrowded"
    NO_TRADE       = "no_trade"


class RegimeResult:
    def __init__(self, regime: Regime, reasons: List[str]):
        self.regime = regime
        self.reasons = reasons

    def __repr__(self) -> str:
        return f"RegimeResult({self.regime.value}, {self.reasons})"


def classify_regime(f: MarketFeatures) -> RegimeResult:
    """
    Classify market regime. Priority: NO_TRADE > SQUEEZE_FLUSH > OVERCROWDED > TRENDING > RANGE_BOUND.
    When 1h OI is unavailable, falls back to 4h OI with a higher threshold.
    When taker data is unavailable, uses funding direction as a proxy.
    """
    # 1. Data quality
    if f.is_stale:
        return RegimeResult(Regime.NO_TRADE, ["Data is stale"])
    if not f.has_trend_data:
        return RegimeResult(Regime.NO_TRADE, ["Insufficient market data"])

    # 2. Squeeze/flush
    if f.has_liq_data and f.total_liq_usd >= LIQ_FLUSH_THRESHOLD_USD:
        if (f.oi_change_1h_pct or 0) <= OI_COLLAPSE_PCT:
            side = f.dominant_liq_side or "mixed"
            return RegimeResult(
                Regime.SQUEEZE_FLUSH,
                [
                    f"Liquidation burst ${f.total_liq_usd / 1e6:.1f}M ({side} liq dominant)",
                    f"OI contracting {f.oi_change_1h_pct:.1f}% – deleveraging",
                ],
            )

    # 3. Overcrowded
    fr = f.funding_rate or 0
    if abs(fr) >= FUNDING_OVERCROWDED:
        side = "long" if fr > 0 else "short"
        return RegimeResult(
            Regime.OVERCROWDED,
            [f"Funding {fr:.4%} exceeds ±{FUNDING_OVERCROWDED:.1%} – {side}s overcrowded"],
        )

    # 4. Trending
    # Use 1h OI when available; fall back to 4h with a higher threshold.
    if f.oi_change_1h_pct is not None:
        oi_growing = f.oi_change_1h_pct >= OI_TREND_MIN_PCT
        oi_label   = f"OI +{f.oi_change_1h_pct:.1f}% (1h)"
    else:
        oi_growing = (f.oi_change_4h_pct or 0) >= OI_TREND_MIN_PCT_4H
        oi_label   = f"OI +{f.oi_change_4h_pct:.1f}% (4h, 1h unavailable)"

    if oi_growing:
        ratio = f.taker_buy_ratio_1h
        if ratio is not None:
            # Normal path: taker data available
            if ratio >= TAKER_BULL_MIN:
                return RegimeResult(Regime.TRENDING_BULL, [oi_label, f"Taker buyers {ratio:.0%}"])
            if ratio <= TAKER_BEAR_MAX:
                return RegimeResult(Regime.TRENDING_BEAR, [oi_label, f"Taker sellers {1-ratio:.0%}"])
        else:
            # Degraded path: use funding direction when taker is unavailable
            if fr > 0:
                return RegimeResult(
                    Regime.TRENDING_BULL,
                    [oi_label, f"Funding +{fr:.4%} implies long bias (taker unavailable)"],
                )
            if fr < 0:
                return RegimeResult(
                    Regime.TRENDING_BEAR,
                    [oi_label, f"Funding {fr:.4%} implies short bias (taker unavailable)"],
                )

    # 5. Range-bound fallback
    oi_val = f.oi_change_1h_pct if f.oi_change_1h_pct is not None else f.oi_change_4h_pct
    ratio_display = f.taker_buy_ratio_1h or 0.5
    return RegimeResult(
        Regime.RANGE_BOUND,
        [f"OI {oi_val:.1f}%, taker {ratio_display:.0%} – no clear trend"],
    )

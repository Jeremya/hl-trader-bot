"""
Liquidation-exhaustion reversal module.
Activates only in SQUEEZE_FLUSH regime.
Higher confidence bar than trend (50 vs 40). Trades smaller.
"""

import logging
from typing import List, Optional

from app.db.models import MarketFeatures, Signal
from app.strategy.crowding import apply_crowding_filter
from app.strategy.regime import Regime, RegimeResult

logger = logging.getLogger(__name__)

LIQ_STRONG_USD   = 5_000_000
LIQ_MODERATE_USD = 3_000_000
OI_RESET_STRONG   = -4.0
OI_RESET_MODERATE = -2.0
ABSORPTION_RATIO  = 0.52

PTS_LIQ_STRONG       = 35
PTS_LIQ_MODERATE     = 25
PTS_OI_RESET_STRONG  = 25
PTS_OI_RESET_MOD     = 15
PTS_ABSORPTION       = 15
PTS_CROWDING_CONFIRM = 10

MIN_REVERSAL_CONFIDENCE = 50


def score_reversal(features: MarketFeatures, regime_result: RegimeResult) -> Optional[Signal]:
    """Score a reversal after a liquidation flush. Returns None if evidence is insufficient."""
    if regime_result.regime != Regime.SQUEEZE_FLUSH:
        return None
    if not features.has_liq_data:
        return None

    long_liq  = features.long_liq_1h_usd or 0
    short_liq = features.short_liq_1h_usd or 0

    if long_liq >= short_liq:
        direction    = "long"
        primary_liq  = long_liq
    else:
        direction    = "short"
        primary_liq  = short_liq

    reasons: List[str] = list(regime_result.reasons)
    confidence = 0.0

    # Liquidation magnitude
    if primary_liq >= LIQ_STRONG_USD:
        confidence += PTS_LIQ_STRONG
        reasons.append(f"Strong flush ${primary_liq / 1e6:.1f}M")
    elif primary_liq >= LIQ_MODERATE_USD:
        confidence += PTS_LIQ_MODERATE
        reasons.append(f"Moderate flush ${primary_liq / 1e6:.1f}M")
    else:
        return None

    # OI reset (must be contracting)
    oi_chg = features.oi_change_1h_pct or 0
    if oi_chg > 0:
        return None   # OI still growing – flush not confirmed
    if oi_chg <= OI_RESET_STRONG:
        confidence += PTS_OI_RESET_STRONG
        reasons.append(f"OI collapsed {oi_chg:.1f}%")
    elif oi_chg <= OI_RESET_MODERATE:
        confidence += PTS_OI_RESET_MOD
        reasons.append(f"OI contracting {oi_chg:.1f}%")

    # Absorption signals
    ratio = features.taker_buy_ratio_1h or 0.5
    if direction == "long" and ratio >= ABSORPTION_RATIO:
        confidence += PTS_ABSORPTION
        reasons.append(f"Buyers absorbing ({ratio:.0%} taker buy)")
    elif direction == "short" and ratio <= (1 - ABSORPTION_RATIO):
        confidence += PTS_ABSORPTION
        reasons.append(f"Sellers absorbing ({1-ratio:.0%} taker sell)")

    # Pre-flush crowding confirmation
    fr = features.funding_rate or 0
    if direction == "long" and fr > 0.005:
        confidence += PTS_CROWDING_CONFIRM
        reasons.append(f"Pre-flush longs were crowded (funding {fr:.4%})")
    elif direction == "short" and fr < -0.005:
        confidence += PTS_CROWDING_CONFIRM
        reasons.append(f"Pre-flush shorts were crowded (funding {fr:.4%})")

    if confidence < MIN_REVERSAL_CONFIDENCE:
        logger.debug(f"Reversal {direction} {features.symbol}: conf {confidence:.0f} < {MIN_REVERSAL_CONFIDENCE}")
        return None

    confidence, filter_notes = apply_crowding_filter(features, confidence, direction)
    reasons.extend(filter_notes)

    if confidence < MIN_REVERSAL_CONFIDENCE:
        logger.debug(f"Reversal {direction} {features.symbol}: crowding filter dropped below threshold")
        return None

    return Signal(
        symbol=features.symbol,
        direction=direction,
        confidence=min(confidence, 95.0),
        reasoning="; ".join(reasons),
        strategy_type="reversal",
        regime=Regime.SQUEEZE_FLUSH.value,
    )

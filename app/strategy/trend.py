"""
Trend / breakout module.
Activates only in TRENDING_BULL or TRENDING_BEAR regime.
Requires at least two confirming factors beyond regime classification.
"""

import logging
from typing import List, Optional

from app.db.models import MarketFeatures, Signal
from app.strategy.crowding import apply_crowding_filter
from app.strategy.regime import Regime, RegimeResult

logger = logging.getLogger(__name__)

OI_1H_STRONG   = 3.0
OI_1H_MODERATE = 1.5
OI_4H_STRONG   = 5.0
OI_4H_MODERATE = 2.0   # used as primary when 1h OI is unavailable
TAKER_STRONG   = 0.60
TAKER_MODERATE = 0.55
FUNDING_CONFIRM_MAX = 0.010

PTS_OI_1H_STRONG    = 25
PTS_OI_1H_MODERATE  = 15
PTS_OI_4H_STRONG    = 20
PTS_OI_4H_MODERATE  = 20  # same weight as 1h moderate when used as primary signal
PTS_TAKER_STRONG    = 25
PTS_TAKER_MODERATE  = 15
PTS_TAKER_4H        = 10
PTS_FUNDING_CONFIRM = 10

MIN_TREND_CONFIDENCE          = 40
MIN_TREND_CONFIDENCE_DEGRADED = 20  # lower bar when taker data is unavailable


def score_trend(features: MarketFeatures, regime_result: RegimeResult) -> Optional[Signal]:
    """Score a trend signal. Returns None if regime is wrong or evidence is insufficient."""
    if regime_result.regime == Regime.TRENDING_BULL:
        direction = "long"
    elif regime_result.regime == Regime.TRENDING_BEAR:
        direction = "short"
    else:
        return None

    taker_available = features.taker_buy_ratio_1h is not None
    reasons: List[str] = list(regime_result.reasons)
    confidence = 0.0

    # OI confirmation
    oi_1h = features.oi_change_1h_pct
    oi_4h = features.oi_change_4h_pct
    if oi_1h is not None:
        if oi_1h >= OI_1H_STRONG:
            confidence += PTS_OI_1H_STRONG
            reasons.append(f"Strong 1h OI +{oi_1h:.1f}%")
        elif oi_1h >= OI_1H_MODERATE:
            confidence += PTS_OI_1H_MODERATE
            reasons.append(f"Moderate 1h OI +{oi_1h:.1f}%")

    if oi_4h is not None:
        if oi_4h >= OI_4H_STRONG:
            confidence += PTS_OI_4H_STRONG
            reasons.append(f"4h OI +{oi_4h:.1f}% – sustained")
        elif oi_4h >= OI_4H_MODERATE and oi_1h is None:
            # 1h OI unavailable – treat 4h as the primary OI signal
            confidence += PTS_OI_4H_MODERATE
            reasons.append(f"4h OI +{oi_4h:.1f}% (1h unavailable, used as primary)")

    # Taker confirmation
    ratio_1h = features.taker_buy_ratio_1h or 0.5
    if direction == "long":
        if ratio_1h >= TAKER_STRONG:
            confidence += PTS_TAKER_STRONG
            reasons.append(f"Strong taker buying {ratio_1h:.0%}")
        elif ratio_1h >= TAKER_MODERATE:
            confidence += PTS_TAKER_MODERATE
            reasons.append(f"Moderate taker buying {ratio_1h:.0%}")
    else:
        sell_ratio = 1 - ratio_1h
        if sell_ratio >= TAKER_STRONG:
            confidence += PTS_TAKER_STRONG
            reasons.append(f"Strong taker selling {sell_ratio:.0%}")
        elif sell_ratio >= TAKER_MODERATE:
            confidence += PTS_TAKER_MODERATE
            reasons.append(f"Moderate taker selling {sell_ratio:.0%}")

    # 4h taker confirmation
    ratio_4h = features.taker_buy_ratio_4h
    if ratio_4h is not None:
        if direction == "long" and ratio_4h >= TAKER_MODERATE:
            confidence += PTS_TAKER_4H
            reasons.append(f"4h taker bullish ({ratio_4h:.0%})")
        elif direction == "short" and ratio_4h <= (1 - TAKER_MODERATE):
            confidence += PTS_TAKER_4H
            reasons.append(f"4h taker bearish ({1-ratio_4h:.0%})")

    # Funding alignment
    fr = features.funding_rate or 0
    if direction == "long" and 0 <= fr <= FUNDING_CONFIRM_MAX:
        confidence += PTS_FUNDING_CONFIRM
        reasons.append(f"Funding healthy ({fr:.4%})")
    elif direction == "short" and -FUNDING_CONFIRM_MAX <= fr <= 0:
        confidence += PTS_FUNDING_CONFIRM
        reasons.append(f"Funding healthy ({fr:.4%})")

    min_conf = MIN_TREND_CONFIDENCE if taker_available else MIN_TREND_CONFIDENCE_DEGRADED
    if confidence < min_conf:
        logger.debug(f"Trend {direction} {features.symbol}: conf {confidence:.0f} < {min_conf}")
        return None

    # Crowding filter
    confidence, filter_notes = apply_crowding_filter(features, confidence, direction)
    reasons.extend(filter_notes)

    if confidence < min_conf:
        logger.debug(f"Trend {direction} {features.symbol}: crowding filter dropped below threshold")
        return None

    return Signal(
        symbol=features.symbol,
        direction=direction,
        confidence=min(confidence, 95.0),
        reasoning="; ".join(reasons),
        strategy_type="trend",
        regime=regime_result.regime.value,
    )

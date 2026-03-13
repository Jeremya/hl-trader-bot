"""
Crowding / carry filter.
Adjusts signal confidence based on funding alignment. Not a signal generator.
"""

from typing import List, Tuple
from app.db.models import MarketFeatures

FUNDING_HEALTHY_MAX  = 0.008
FUNDING_ELEVATED_MIN = 0.008
FUNDING_HIGH_MIN     = 0.012
ALIGNED_BONUS        =  5.0
ELEVATED_PENALTY     = -10.0
HIGH_PENALTY         = -20.0


def apply_crowding_filter(
    features: MarketFeatures,
    confidence: float,
    direction: str,
) -> Tuple[float, List[str]]:
    """Adjust confidence for crowding. Returns (adjusted_confidence, notes)."""
    fr = features.funding_rate
    if fr is None:
        return confidence, []

    notes: List[str] = []
    adjustment = 0.0

    if direction == "long":
        if 0 < fr <= FUNDING_HEALTHY_MAX:
            adjustment = ALIGNED_BONUS
            notes.append(f"Funding healthy positive ({fr:.4%}) – supports long")
        elif fr > FUNDING_ELEVATED_MIN:
            adjustment = ELEVATED_PENALTY if fr < FUNDING_HIGH_MIN else HIGH_PENALTY
            notes.append(f"Funding elevated ({fr:.4%}) – longs crowded, reducing conviction")
        elif fr < -FUNDING_HEALTHY_MAX:
            adjustment = ALIGNED_BONUS
            notes.append(f"Funding negative ({fr:.4%}) – shorts paying, supports long")
    elif direction == "short":
        if -FUNDING_HEALTHY_MAX <= fr < 0:
            adjustment = ALIGNED_BONUS
            notes.append(f"Funding healthy negative ({fr:.4%}) – supports short")
        elif fr < -FUNDING_ELEVATED_MIN:
            adjustment = ELEVATED_PENALTY if fr > -FUNDING_HIGH_MIN else HIGH_PENALTY
            notes.append(f"Funding negative ({fr:.4%}) – shorts crowded, reducing conviction")
        elif fr > FUNDING_HEALTHY_MAX:
            adjustment = ALIGNED_BONUS
            notes.append(f"Funding positive ({fr:.4%}) – longs paying, supports short")

    return confidence + adjustment, notes

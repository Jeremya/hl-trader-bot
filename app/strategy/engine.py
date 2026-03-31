"""
Strategy engine – orchestrates regime + strategy modules.
Entry point: run_strategy(features) -> Optional[Signal]
Also owns signal persistence helpers.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from app.db.database import get_db, log_event
from app.db.models import MarketFeatures, Signal
from app.strategy.regime import classify_regime
from app.strategy.trend import score_trend
from app.strategy.reversal import score_reversal

logger = logging.getLogger(__name__)

SIGNAL_COOLDOWN_HOURS = 4
MIN_EMIT_CONFIDENCE   = 35.0
REGIME_PERSIST_TICKS = 3  # consecutive ticks required before firing a signal
ACTIONABLE_REGIMES   = frozenset({"trending_bull", "trending_bear", "squeeze_flush"})

_last_signal_time: Dict[tuple[str, str, str], datetime] = {}


def _in_cooldown(key: tuple[str, str, str]) -> bool:
    last = _last_signal_time.get(key)
    if last is None:
        return False
    return datetime.now(timezone.utc) - last < timedelta(hours=SIGNAL_COOLDOWN_HOURS)


def _mark_cooldown(key: tuple[str, str, str]) -> None:
    _last_signal_time[key] = datetime.now(timezone.utc)


def _has_open_position(symbol: str) -> bool:
    """
    Return True if an open position already exists for this symbol so we
    don't send a duplicate alert. Checks live Hyperliquid positions and
    dry-run simulated orders.
    """
    with get_db() as conn:
        live = conn.execute(
            "SELECT COUNT(*) FROM positions_snapshot WHERE symbol = ?", (symbol,)
        ).fetchone()[0]
        if live > 0:
            return True
        simulated = conn.execute(
            "SELECT COUNT(*) FROM orders WHERE symbol = ? AND status = 'simulated'",
            (symbol,),
        ).fetchone()[0]
        return simulated > 0


def _regime_persists(symbol: str, regime_value: str, n: int = REGIME_PERSIST_TICKS) -> bool:
    """Return True only if the last n market_features rows for symbol all show regime_value.

    Uses the same get_db() pattern as _has_open_position. Opens its own
    connection — no conn argument needed from run_strategy().

    market_data_loop() calls _save_features() before run_strategy(), so the
    current tick's regime IS already in the DB when this query runs.
    """
    with get_db() as conn:
        rows = conn.execute(
            "SELECT regime FROM market_features"
            " WHERE symbol = ? ORDER BY captured_at DESC LIMIT ?",
            (symbol, n),
        ).fetchall()
    if len(rows) < n:
        return False
    return all(row["regime"] == regime_value for row in rows)


def run_strategy(features: MarketFeatures) -> Optional[Signal]:
    """
    Full strategy pipeline for one symbol.
    1. Open-position check
    2. Regime classification
    3. Persistence gate (actionable regimes only)
    4. Trend module, then reversal module
    5. Final confidence gate
    6. Cooldown check
    """
    if _has_open_position(features.symbol):
        logger.debug(f"{features.symbol}: skipping – open position already exists")
        return None

    regime_result = classify_regime(features)
    logger.debug(f"{features.symbol}: regime={regime_result.regime.value}")

    # Persistence gate: only fire if this regime has held for REGIME_PERSIST_TICKS
    # consecutive ticks. Prevents signals on transient 1-2 tick regime flips.
    if regime_result.regime.value in ACTIONABLE_REGIMES:
        if not _regime_persists(features.symbol, regime_result.regime.value):
            logger.debug(
                f"{features.symbol}: regime {regime_result.regime.value!r} "
                f"not yet persisted for {REGIME_PERSIST_TICKS} ticks"
            )
            return None

    signal = score_trend(features, regime_result)
    if signal is None:
        signal = score_reversal(features, regime_result)

    if signal is None:
        return None

    if signal.confidence < MIN_EMIT_CONFIDENCE:
        logger.debug(f"{features.symbol}: final confidence {signal.confidence:.0f} below {MIN_EMIT_CONFIDENCE}")
        return None

    cooldown_key = (
        signal.symbol.upper(),
        signal.direction,
        signal.strategy_type,
    )
    if _in_cooldown(cooldown_key):
        logger.debug(f"{features.symbol}: in cooldown for {signal.direction}/{signal.strategy_type}")
        return None

    _mark_cooldown(cooldown_key)
    logger.info(
        f"Signal: {signal.symbol} {signal.direction} conf={signal.confidence:.0f} "
        f"[{signal.strategy_type}/{signal.regime}]"
    )
    return signal


def save_signal(signal: Signal, price: float | None = None) -> int:
    """Persist a signal and return its DB id."""
    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO signals
                (symbol, direction, confidence, reasoning,
                 strategy_type, regime,
                 invalidation_price, take_profit_idea, suggested_size, status,
                 price_at_signal)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                signal.symbol, signal.direction, signal.confidence, signal.reasoning,
                signal.strategy_type, signal.regime,
                signal.invalidation_price, signal.take_profit_idea,
                signal.suggested_size, signal.status,
                price,
            ),
        )
        signal_id = cursor.lastrowid

    log_event(
        "signal_created",
        f"Signal: {signal.symbol} {signal.direction} conf={signal.confidence:.0f} [{signal.strategy_type}/{signal.regime}]",
    )
    return signal_id


def get_recent_signals(limit: int = 20) -> List[dict]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM signals ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]

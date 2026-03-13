"""
Risk engine – validates every proposed trade before it reaches the execution layer.

All order placement MUST pass through check_trade(). There is no alternate path.
"""

import logging
from datetime import date, datetime, timedelta, timezone

from app.config import settings
from app.db.database import get_db
from app.db.models import RiskCheckResult, Signal

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# In-memory system state
# These are updated via the control endpoints and Telegram commands.
# ---------------------------------------------------------------------------
_kill_switch_active: bool = False
_bot_paused: bool = False


# ---------------------------------------------------------------------------
# State accessors
# ---------------------------------------------------------------------------

def is_kill_switch_active() -> bool:
    return _kill_switch_active


def is_bot_paused() -> bool:
    return _bot_paused


def activate_kill_switch() -> None:
    global _kill_switch_active
    _kill_switch_active = True
    logger.warning("KILL SWITCH ACTIVATED – all trading halted")


def deactivate_kill_switch() -> None:
    global _kill_switch_active
    _kill_switch_active = False
    logger.info("Kill switch deactivated")


def pause_bot() -> None:
    global _bot_paused
    _bot_paused = True
    logger.info("Bot paused")


def resume_bot() -> None:
    global _bot_paused
    _bot_paused = False
    logger.info("Bot resumed")


# ---------------------------------------------------------------------------
# Daily risk state helpers
# ---------------------------------------------------------------------------

def get_today_risk_state() -> dict:
    """Get today's risk row, creating it if it doesn't exist."""
    today = date.today().isoformat()
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM daily_risk_state WHERE date = ?", (today,)
        ).fetchone()
        if not row:
            conn.execute("INSERT INTO daily_risk_state (date) VALUES (?)", (today,))
            return {"date": today, "realized_pnl": 0.0, "trade_count": 0, "last_stop_at": None}
        return dict(row)


# ---------------------------------------------------------------------------
# Core check
# ---------------------------------------------------------------------------

def check_trade(signal: Signal, proposed_size: float) -> RiskCheckResult:
    """
    Run all risk checks for a proposed trade.

    Returns RiskCheckResult with passed=True only when every check is satisfied.
    If the kill switch is active we return immediately without further checks.
    """
    result = RiskCheckResult(passed=True)

    # 1. Kill switch – hard stop
    if _kill_switch_active:
        result.add_failure("Kill switch is active")
        return result

    # 2. Bot paused
    if _bot_paused:
        result.add_failure("Bot is paused")
        return result

    # 3. Live mode requires full config
    if settings.is_live and not settings.hyperliquid_configured:
        result.add_failure("Live mode requires Hyperliquid credentials")

    # 4. Symbol allowlist
    if signal.symbol.upper() not in settings.allowed_symbols_list:
        result.add_failure(f"Symbol {signal.symbol} not in allowlist ({settings.allowed_symbols})")

    # 5. Position size cap
    if proposed_size > settings.max_position_size_usd:
        result.add_failure(
            f"Size ${proposed_size:.2f} exceeds max ${settings.max_position_size_usd:.2f}"
        )

    # 6. Daily loss limit
    state = get_today_risk_state()
    if state["realized_pnl"] < 0 and abs(state["realized_pnl"]) >= settings.max_daily_loss_usd:
        result.add_failure(
            f"Daily loss limit reached: ${abs(state['realized_pnl']):.2f} / ${settings.max_daily_loss_usd:.2f}"
        )

    # 7. Max concurrent positions
    with get_db() as conn:
        open_count = conn.execute(
            "SELECT COUNT(*) as cnt FROM positions_snapshot WHERE mode = ?",
            (settings.trading_mode,),
        ).fetchone()["cnt"]
    if open_count >= settings.max_concurrent_positions:
        result.add_failure(
            f"Max concurrent positions reached ({open_count}/{settings.max_concurrent_positions})"
        )

    # 8. Cooldown after stop
    if state.get("last_stop_at"):
        last_stop = datetime.fromisoformat(state["last_stop_at"])
        cooldown_end = last_stop + timedelta(minutes=settings.cooldown_minutes_after_stop)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if now < cooldown_end:
            remaining_min = int((cooldown_end - now).total_seconds() // 60)
            result.add_failure(f"Cooldown active – {remaining_min} min remaining")

    if result.passed:
        logger.info(f"Risk check PASSED for {signal.symbol} {signal.direction}")
    else:
        logger.warning(f"Risk check FAILED for {signal.symbol}: {result.notes}")

    return result

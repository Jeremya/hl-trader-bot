"""
Telegram bot handlers.

Commands: /status /positions /signals /mode /pause /resume /kill /approve_<id> /reject_<id>
Outbound helpers: send_message, send_signal_alert
"""

import logging
import re

from app.config import settings
from app.db.database import get_db, log_event
from app.db.models import Signal
from app.execution.engine import (
    build_preview,
    execute_dry_run,
    execute_live,
    save_preview,
)
from app.risk.engine import (
    activate_kill_switch,
    is_bot_paused,
    is_kill_switch_active,
    pause_bot,
    resume_bot,
)
from app.strategy.engine import get_recent_signals

logger = logging.getLogger(__name__)

# Set by setup_bot() at startup
_telegram_app = None
_APPROVAL_CMD_RE = re.compile(r"^/(approve|reject)_(\d+)$")


def get_telegram_app():
    return _telegram_app


# ---------------------------------------------------------------------------
# Outbound helpers
# ---------------------------------------------------------------------------

async def send_message(text: str) -> None:
    """Send a plain (HTML-formatted) message to the configured chat."""
    if not settings.telegram_configured or _telegram_app is None:
        return
    try:
        await _telegram_app.bot.send_message(
            chat_id=settings.telegram_chat_id,
            text=text,
            parse_mode="HTML",
        )
    except Exception as exc:
        logger.error(f"Telegram send failed: {exc}")


async def send_signal_alert(signal) -> None:
    """Format and send a signal alert with inline approval buttons."""
    if not settings.telegram_configured or _telegram_app is None:
        return
    try:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        icon = "🟢" if signal.direction == "long" else "🔴"
        mode_tag = "DRY RUN" if settings.trading_mode == "dry_run" else "⚡ LIVE"
        strategy_tag = getattr(signal, "strategy_type", "unknown").upper()
        regime_tag = getattr(signal, "regime", "unknown")
        text = (
            f"{icon} <b>{signal.symbol} {signal.direction.upper()}</b>  [{strategy_tag} / {regime_tag}]\n"
            f"Confidence: {signal.confidence:.0f}\n"
            f"Reason: {signal.reasoning}\n"
            f"Mode: {mode_tag}"
        )
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Approve", callback_data=f"approve_{signal.id}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"reject_{signal.id}"),
        ]])
        await _telegram_app.bot.send_message(
            chat_id=settings.telegram_chat_id,
            text=text,
            parse_mode="HTML",
            reply_markup=keyboard,
        )
    except Exception as exc:
        logger.error(f"Telegram signal alert failed: {exc}")


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------

async def cmd_status(update, context) -> None:
    killed = "YES ⛔" if is_kill_switch_active() else "NO ✅"
    paused = "YES ⏸" if is_bot_paused() else "NO ✅"
    await update.message.reply_text(
        f"<b>Status</b>\n"
        f"Mode: {settings.trading_mode}\n"
        f"Kill switch: {killed}\n"
        f"Paused: {paused}",
        parse_mode="HTML",
    )


async def cmd_positions(update, context) -> None:
    from app.integrations.hyperliquid.client import get_positions

    positions = await get_positions()
    if not positions:
        await update.message.reply_text("No open positions")
        return

    lines = ["<b>Positions</b>"]
    for p in positions:
        sign = "+" if (p.get("unrealized_pnl") or 0) >= 0 else ""
        lines.append(
            f"{p['symbol']}: {p['size']:+.4f} @ {p['entry_price']:.2f}  "
            f"PnL: {sign}{p.get('unrealized_pnl', 0):.2f}"
        )
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_signals(update, context) -> None:
    signals = get_recent_signals(5)
    if not signals:
        await update.message.reply_text("No recent signals")
        return

    lines = ["<b>Recent Signals</b>"]
    for s in signals:
        lines.append(f"{s['symbol']} {s['direction']}  conf={s['confidence']:.0f}  [{s['status']}]")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_mode(update, context) -> None:
    await update.message.reply_text(
        f"Trading mode: <b>{settings.trading_mode}</b>", parse_mode="HTML"
    )


async def cmd_pause(update, context) -> None:
    pause_bot()
    log_event("bot_paused", "Bot paused via Telegram")
    await update.message.reply_text("Bot paused ⏸")


async def cmd_resume(update, context) -> None:
    resume_bot()
    log_event("bot_resumed", "Bot resumed via Telegram")
    await update.message.reply_text("Bot resumed ▶️")


async def cmd_kill(update, context) -> None:
    activate_kill_switch()
    log_event("kill_switch_activated", "Kill switch activated via Telegram")
    await update.message.reply_text("⛔ <b>KILL SWITCH ACTIVATED</b>\nAll trading halted.", parse_mode="HTML")


async def _process_approval(action: str, signal_id: int, reply_fn) -> None:
    """
    Shared approve/reject logic for text commands and inline keyboard buttons.
    reply_fn: async callable accepting a str message.
    """
    # Atomically claim the signal: only one concurrent caller wins this UPDATE.
    # Using WHERE status='new' as the guard eliminates the TOCTOU window between
    # the old SELECT-then-check pattern.
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE signals SET status = 'processing' WHERE id = ? AND status = 'new'",
            (signal_id,),
        )
        claimed = cur.rowcount == 1
        signal_row = conn.execute("SELECT * FROM signals WHERE id = ?", (signal_id,)).fetchone()

    if not signal_row:
        await reply_fn(f"Signal {signal_id} not found")
        return

    if not claimed:
        await reply_fn(f"Signal {signal_id} already processed (status: {signal_row['status']})")
        return

    signal = Signal(
        id=signal_row["id"],
        symbol=signal_row["symbol"],
        direction=signal_row["direction"],
        confidence=signal_row["confidence"],
        reasoning=signal_row["reasoning"],
        strategy_type=signal_row["strategy_type"],
        regime=signal_row["regime"],
        invalidation_price=signal_row["invalidation_price"],
        take_profit_idea=signal_row["take_profit_idea"],
        suggested_size=signal_row["suggested_size"],
        status=signal_row["status"],
    )

    try:
        if action == "reject":
            with get_db() as conn:
                conn.execute("UPDATE signals SET status = 'rejected' WHERE id = ?", (signal_id,))
                conn.execute(
                    "UPDATE trade_previews SET approval_status = 'rejected' "
                    "WHERE signal_id = ? AND approval_status = 'pending'",
                    (signal_id,),
                )
            log_event("signal_rejected", f"Signal rejected: id={signal_id}")
            await reply_fn(f"Rejected signal {signal_id}")
            return

        from app.integrations.hyperliquid.client import get_mid_price, live_execution_ready
        price = await get_mid_price(signal.symbol)

        preview = build_preview(signal, price=price)
        preview_id = save_preview(preview)

        if not preview.risk_check_passed:
            with get_db() as conn:
                conn.execute("UPDATE signals SET status = 'blocked' WHERE id = ?", (signal_id,))
                conn.execute(
                    "UPDATE trade_previews SET approval_status = 'rejected' WHERE id = ?",
                    (preview_id,),
                )
            log_event(
                "signal_blocked",
                f"Approved signal blocked by risk checks: id={signal_id}",
                {"preview_id": preview_id, "risk_notes": preview.risk_notes},
            )
            await reply_fn(
                f"Signal {signal_id} blocked by risk checks.\n{preview.risk_notes or 'No details'}"
            )
            return

        with get_db() as conn:
            conn.execute("UPDATE signals SET status = 'approved' WHERE id = ?", (signal_id,))
            conn.execute(
                "UPDATE trade_previews SET approval_status = 'approved' WHERE id = ?",
                (preview_id,),
            )

        if settings.trading_mode == "dry_run":
            order = execute_dry_run(preview_id)
            with get_db() as conn:
                conn.execute("UPDATE signals SET status = 'executed' WHERE id = ?", (signal_id,))
            await reply_fn(
                f"✅ Approved signal {signal_id}\n"
                f"Dry-run order: #{order.id} {order.side} {order.size:.4f} {order.symbol}"
            )
            return

        # Live mode guard
        if not live_execution_ready():
            with get_db() as conn:
                conn.execute("UPDATE signals SET status = 'blocked' WHERE id = ?", (signal_id,))
                conn.execute(
                    "UPDATE trade_previews SET approval_status = 'rejected' WHERE id = ?",
                    (preview_id,),
                )
            await reply_fn("⛔ Live execution not yet implemented. Switch to dry_run mode.")
            return

        order = await execute_live(preview_id)
        if order.status == "filled":
            with get_db() as conn:
                conn.execute("UPDATE signals SET status = 'executed' WHERE id = ?", (signal_id,))
            await reply_fn(
                f"✅ Live order: #{order.id} {order.side} {order.size:.4f} {order.symbol}"
            )
        else:
            with get_db() as conn:
                conn.execute("UPDATE signals SET status = 'failed' WHERE id = ?", (signal_id,))
            await reply_fn(f"⚠️ Execution failed.\n{order.error_message or 'Unknown error'}")

    except Exception as exc:
        # Unexpected failure after claiming the signal — mark failed so it doesn't
        # stay stuck in 'processing' and block future approval attempts.
        logger.error(f"Unexpected error processing signal {signal_id}: {exc}")
        with get_db() as conn:
            conn.execute("UPDATE signals SET status = 'failed' WHERE id = ?", (signal_id,))
        await reply_fn(f"⚠️ Unexpected error processing signal {signal_id}.")


async def cmd_signal_approval(update, context) -> None:
    text = (update.message.text or "").strip()
    match = _APPROVAL_CMD_RE.match(text)
    if not match:
        await update.message.reply_text("Usage: /approve_<signal_id> or /reject_<signal_id>")
        return
    action, signal_id_raw = match.groups()
    try:
        signal_id = int(signal_id_raw)
    except ValueError:
        await update.message.reply_text("Invalid signal ID")
        return
    await _process_approval(action, signal_id, update.message.reply_text)


async def handle_button(update, context) -> None:
    """Handle inline keyboard button presses for signal approve/reject."""
    query = update.callback_query
    await query.answer()
    data = query.data or ""
    parts = data.split("_", 1)
    if len(parts) != 2 or parts[0] not in ("approve", "reject"):
        await query.edit_message_text("Invalid action")
        return
    try:
        signal_id = int(parts[1])
    except ValueError:
        await query.edit_message_text("Invalid signal ID")
        return

    async def reply(msg: str) -> None:
        await query.edit_message_text(msg)

    await _process_approval(parts[0], signal_id, reply)


async def cmd_pnl(update, context) -> None:
    from zoneinfo import ZoneInfo
    from app.db.database import get_pnl_summary
    _CHICAGO = ZoneInfo("America/Chicago")
    pnl = get_pnl_summary(_CHICAGO)
    sign_u = "+" if pnl["unrealized"] >= 0 else ""
    sign_r = "+" if pnl["realized"] >= 0 else ""
    await update.message.reply_text(
        f"<b>PnL Summary</b>\n"
        f"Unrealized: {sign_u}{pnl['unrealized']:.2f}\n"
        f"Realized today: {sign_r}{pnl['realized']:.2f}\n"
        f"Trades today: {pnl['trade_count']}",
        parse_mode="HTML",
    )


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------

def setup_bot():
    """Build and return the Telegram Application, or None if not configured."""
    global _telegram_app

    if not settings.telegram_configured:
        logger.warning("Telegram not configured – bot will not start")
        return None

    try:
        from telegram.ext import Application, CommandHandler, MessageHandler, filters

        app = Application.builder().token(settings.telegram_bot_token).build()
        app.add_handler(CommandHandler("status", cmd_status))
        app.add_handler(CommandHandler("positions", cmd_positions))
        app.add_handler(CommandHandler("signals", cmd_signals))
        app.add_handler(CommandHandler("mode", cmd_mode))
        app.add_handler(CommandHandler("pause", cmd_pause))
        app.add_handler(CommandHandler("resume", cmd_resume))
        app.add_handler(CommandHandler("kill", cmd_kill))
        app.add_handler(MessageHandler(filters.Regex(_APPROVAL_CMD_RE.pattern), cmd_signal_approval))
        from telegram.ext import CallbackQueryHandler
        app.add_handler(CommandHandler("pnl", cmd_pnl))
        app.add_handler(CallbackQueryHandler(handle_button))

        _telegram_app = app
        logger.info("Telegram bot configured")
        return app

    except ImportError:
        logger.error("python-telegram-bot not installed – run: pip install python-telegram-bot")
        return None
    except Exception as exc:
        logger.error(f"Telegram bot setup failed: {exc}")
        return None

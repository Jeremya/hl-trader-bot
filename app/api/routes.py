"""FastAPI routes – dashboard, settings, signals, orders, and control endpoints."""

import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.config import settings
from app.db.database import get_db, log_event
from app.risk.engine import (
    activate_kill_switch,
    deactivate_kill_switch,
    is_bot_paused,
    is_kill_switch_active,
    pause_bot,
    resume_bot,
)
from app.services.orchestrator import _health_cache
from app.strategy.engine import get_recent_signals

logger = logging.getLogger(__name__)

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")

_CHICAGO = ZoneInfo("America/Chicago")


def _to_chicago(value) -> str:
    """Convert a UTC datetime string or datetime object to Chicago time."""
    if value is None:
        return "—"
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_CHICAGO).strftime("%Y-%m-%d %H:%M:%S")


templates.env.filters["chicago"] = _to_chicago


# ---------------------------------------------------------------------------
# DB helpers (local to routes – keep routes thin)
# ---------------------------------------------------------------------------

def _recent_events(limit: int = 30) -> list:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM events ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def _recent_orders(limit: int = 20) -> list:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM orders ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def _current_positions() -> list:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM positions_snapshot ORDER BY captured_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def _pnl_summary() -> dict:
    """Unrealized PnL from open positions + today's realized PnL."""
    today = datetime.now(_CHICAGO).date().isoformat()
    with get_db() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(unrealized_pnl), 0) as total FROM positions_snapshot"
        ).fetchone()
        unrealized = row["total"] if row else 0.0

        row = conn.execute(
            "SELECT realized_pnl, trade_count FROM daily_risk_state WHERE date = ?", (today,)
        ).fetchone()
        realized     = row["realized_pnl"] if row else 0.0
        trade_count  = row["trade_count"]  if row else 0

    return {"unrealized": unrealized, "realized": realized, "trade_count": trade_count}


def _latest_market_features() -> list:
    """Most recent market snapshot per symbol."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM market_features
            WHERE captured_at = (
                SELECT MAX(captured_at) FROM market_features mf2
                WHERE mf2.symbol = market_features.symbol
            )
            ORDER BY symbol
            """
        ).fetchall()
    return [dict(r) for r in rows]


def _system_ctx() -> dict:
    """Common template context values."""
    return {
        "trading_mode": settings.trading_mode,
        "kill_switch_active": is_kill_switch_active(),
        "bot_paused": is_bot_paused(),
    }


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    cg_ok = _health_cache.get("coinglass_ok") if settings.coinglass_configured else None
    hl_ok = _health_cache.get("hyperliquid_ok") if settings.hyperliquid_configured else None

    ctx = _system_ctx()
    ctx.update(
        request=request,
        coinglass_ok=cg_ok,
        hyperliquid_ok=hl_ok,
        coinglass_configured=settings.coinglass_configured,
        hyperliquid_configured=settings.hyperliquid_configured,
        telegram_configured=settings.telegram_configured,
        signals=get_recent_signals(10),
        positions=_current_positions(),
        orders=_recent_orders(10),
        events=_recent_events(20),
        market_features=_latest_market_features(),
        pnl=_pnl_summary(),
    )
    return templates.TemplateResponse("dashboard.html", ctx)


@router.get("/signals", response_class=HTMLResponse)
async def signals_page(request: Request):
    ctx = _system_ctx()
    ctx.update(request=request, signals=get_recent_signals(50))
    return templates.TemplateResponse("signals.html", ctx)


@router.get("/signals/analytics", response_class=HTMLResponse)
async def signals_analytics(request: Request):
    from app.db.database import get_win_rate_stats
    ctx = _system_ctx()
    ctx.update(request=request, stats=get_win_rate_stats())
    return templates.TemplateResponse("signals_analytics.html", ctx)


@router.get("/signals/{signal_id}", response_class=HTMLResponse)
async def signal_detail(request: Request, signal_id: int):
    from app.db.database import get_signal_detail
    from fastapi import HTTPException
    detail = get_signal_detail(
        signal_id,
        staleness_window_secs=settings.coinglass_poll_interval * 2,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="Signal not found")
    ctx = _system_ctx()
    ctx.update(request=request, signal=detail)
    return templates.TemplateResponse("signal_detail.html", ctx)


@router.get("/orders", response_class=HTMLResponse)
async def orders_page(request: Request):
    ctx = _system_ctx()
    ctx.update(request=request, orders=_recent_orders(50))
    return templates.TemplateResponse("orders.html", ctx)


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    from app.risk.engine import get_risk_config
    cfg = get_risk_config()
    saved = request.query_params.get("saved") == "1"
    ctx = _system_ctx()
    ctx.update(
        request=request,
        allowed_symbols=cfg["allowed_symbols"],
        max_position_size_usd=cfg["max_position_size_usd"],
        max_daily_loss_usd=cfg["max_daily_loss_usd"],
        max_leverage=cfg["max_leverage"],
        max_concurrent_positions=cfg["max_concurrent_positions"],
        per_trade_risk_pct=cfg["per_trade_risk_pct"],
        cooldown_minutes=cfg["cooldown_minutes"],
        coinglass_configured=settings.coinglass_configured,
        hyperliquid_configured=settings.hyperliquid_configured,
        telegram_configured=settings.telegram_configured,
        auto_execute=settings.auto_execute,
        saved=saved,
    )
    return templates.TemplateResponse("settings.html", ctx)


@router.post("/settings", response_class=HTMLResponse)
async def settings_save(request: Request):
    from app.db.database import set_setting
    from app.risk.engine import get_risk_config

    form = await request.form()
    errors = {}

    def _parse_float(key: str, min_val: float = 0.0):
        raw = (form.get(key) or "").strip()
        try:
            val = float(raw)
            if val <= min_val:
                return None, f"Must be > {min_val}"
            return val, None
        except ValueError:
            return None, "Must be a number"

    def _parse_int(key: str, min_val: int = 0):
        raw = (form.get(key) or "").strip()
        try:
            val = int(raw)
            if val <= min_val:
                return None, f"Must be > {min_val}"
            return val, None
        except ValueError:
            return None, "Must be a whole number"

    max_position, err = _parse_float("max_position_size_usd")
    if err:
        errors["max_position_size_usd"] = err

    max_leverage, err = _parse_float("max_leverage")
    if err:
        errors["max_leverage"] = err

    max_daily_loss, err = _parse_float("max_daily_loss_usd")
    if err:
        errors["max_daily_loss_usd"] = err

    max_concurrent, err = _parse_int("max_concurrent_positions")
    if err:
        errors["max_concurrent_positions"] = err

    per_trade_risk, err = _parse_float("per_trade_risk_pct")
    if err:
        errors["per_trade_risk_pct"] = err

    cooldown, err = _parse_int("cooldown_minutes", min_val=-1)
    if err:
        errors["cooldown_minutes"] = err

    allowed_symbols_raw = (form.get("allowed_symbols") or "").strip()
    allowed_list = [s.strip().upper() for s in allowed_symbols_raw.split(",") if s.strip()]
    if not allowed_list:
        errors["allowed_symbols"] = "At least one symbol required"

    def _render_settings(extra=None):
        cfg = get_risk_config()
        ctx = _system_ctx()
        ctx.update(
            request=request,
            allowed_symbols=cfg["allowed_symbols"],
            max_position_size_usd=cfg["max_position_size_usd"],
            max_daily_loss_usd=cfg["max_daily_loss_usd"],
            max_leverage=cfg["max_leverage"],
            max_concurrent_positions=cfg["max_concurrent_positions"],
            per_trade_risk_pct=cfg["per_trade_risk_pct"],
            cooldown_minutes=cfg["cooldown_minutes"],
            coinglass_configured=settings.coinglass_configured,
            hyperliquid_configured=settings.hyperliquid_configured,
            telegram_configured=settings.telegram_configured,
            auto_execute=settings.auto_execute,
            errors=errors,
            **(extra or {}),
        )
        return templates.TemplateResponse("settings.html", ctx)

    if errors:
        return _render_settings()

    try:
        set_setting("max_position_size_usd", str(max_position))
        set_setting("max_leverage", str(max_leverage))
        set_setting("max_daily_loss_usd", str(max_daily_loss))
        set_setting("max_concurrent_positions", str(max_concurrent))
        set_setting("per_trade_risk_pct", str(per_trade_risk))
        set_setting("cooldown_minutes", str(cooldown))
        set_setting("allowed_symbols", ",".join(allowed_list))
        log_event("settings_saved", "Risk settings updated via UI")
    except Exception as exc:
        logger.error(f"Failed to save settings: {exc}")
        return _render_settings({"save_error": "Failed to save settings. Please try again."})

    return RedirectResponse("/settings?saved=1", status_code=303)


# ---------------------------------------------------------------------------
# Control endpoints
# ---------------------------------------------------------------------------

@router.post("/control/kill")
async def control_kill():
    activate_kill_switch()
    log_event("kill_switch_activated", "Kill switch activated via UI")
    return RedirectResponse("/", status_code=303)


@router.post("/control/unkill")
async def control_unkill():
    deactivate_kill_switch()
    log_event("kill_switch_deactivated", "Kill switch deactivated via UI")
    return RedirectResponse("/", status_code=303)


@router.post("/control/pause")
async def control_pause():
    pause_bot()
    log_event("bot_paused", "Bot paused via UI")
    return RedirectResponse("/", status_code=303)


@router.post("/control/resume")
async def control_resume():
    resume_bot()
    log_event("bot_resumed", "Bot resumed via UI")
    return RedirectResponse("/", status_code=303)


@router.post("/control/close-position")
async def control_close_position(request: Request):
    from app.integrations.hyperliquid.client import get_mid_price

    form = await request.form()
    symbol = (form.get("symbol") or "").strip().upper()
    if not symbol:
        return RedirectResponse("/", status_code=303)

    close_price = await get_mid_price(symbol)

    with get_db() as conn:
        order = conn.execute(
            "SELECT id, side, size, price FROM orders WHERE symbol = ? AND status = 'simulated' LIMIT 1",
            (symbol,),
        ).fetchone()

        pnl = None
        if order and close_price and order["price"]:
            if order["side"] == "buy":
                pnl = (close_price - order["price"]) * order["size"]
            else:
                pnl = (order["price"] - close_price) * order["size"]

        conn.execute("DELETE FROM positions_snapshot WHERE symbol = ?", (symbol,))
        conn.execute(
            "UPDATE orders SET status = 'closed', close_price = ?, pnl = ? WHERE symbol = ? AND status = 'simulated'",
            (close_price, pnl, symbol),
        )

        # Update today's realized PnL
        if pnl is not None:
            today = datetime.now(_CHICAGO).date().isoformat()
            conn.execute(
                """
                INSERT INTO daily_risk_state (date, realized_pnl, trade_count)
                    VALUES (?, ?, 1)
                ON CONFLICT(date) DO UPDATE SET
                    realized_pnl = realized_pnl + excluded.realized_pnl,
                    trade_count  = trade_count + 1,
                    updated_at   = CURRENT_TIMESTAMP
                """,
                (today, pnl),
            )

    log_event("position_closed", f"Position force-closed via UI: {symbol}",
              {"close_price": close_price, "pnl": pnl})
    return RedirectResponse("/", status_code=303)


# ---------------------------------------------------------------------------
# JSON API (for lightweight polling from the UI)
# ---------------------------------------------------------------------------

@router.post("/control/test-telegram")
async def control_test_telegram(request: Request):
    from app.bot.handlers import send_message

    try:
        await send_message("✅ Test message from Trading Assistant – Telegram is working.")
        result = "ok"
    except Exception as exc:
        result = str(exc)

    from app.risk.engine import get_risk_config
    cfg = get_risk_config()
    ctx = _system_ctx()
    ctx.update(
        request=request,
        allowed_symbols=cfg["allowed_symbols"],
        max_position_size_usd=cfg["max_position_size_usd"],
        max_daily_loss_usd=cfg["max_daily_loss_usd"],
        max_leverage=cfg["max_leverage"],
        max_concurrent_positions=cfg["max_concurrent_positions"],
        per_trade_risk_pct=cfg["per_trade_risk_pct"],
        cooldown_minutes=cfg["cooldown_minutes"],
        coinglass_configured=settings.coinglass_configured,
        hyperliquid_configured=settings.hyperliquid_configured,
        telegram_configured=settings.telegram_configured,
        auto_execute=settings.auto_execute,
        telegram_test_result=result,
    )
    return templates.TemplateResponse("settings.html", ctx)


@router.get("/api/positions")
async def api_positions():
    """JSON endpoint for dashboard auto-refresh."""
    return _current_positions()


@router.get("/api/status")
async def api_status():
    return {
        "trading_mode": settings.trading_mode,
        "kill_switch_active": is_kill_switch_active(),
        "bot_paused": is_bot_paused(),
        "coinglass_configured": settings.coinglass_configured,
        "hyperliquid_configured": settings.hyperliquid_configured,
        "telegram_configured": settings.telegram_configured,
    }

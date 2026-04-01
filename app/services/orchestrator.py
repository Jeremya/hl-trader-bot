"""
Background orchestration service.
market_data_loop: CoinGlass poll → build_features → run_strategy → alert
positions_loop:   Hyperliquid position snapshot refresh
"""

# market_data_loop():
#
#   ┌─ every 60s ─────────────────────────────────────────────────────────────┐
#   │  _expire_stale_signals()  [always, outside kill switch guard]           │
#   │  if kill_switch or paused or not configured: skip rest                 │
#   │  if >24h since last prune: _prune_old_features()                       │
#   │  for symbol in allowed_symbols:                                         │
#   │    get_market_snapshot() → build_features() → classify_regime()         │
#   │    → _save_features() → run_strategy()                                  │
#   │    → if signal: save_signal() + send_signal_alert()                     │
#   │    → _health_cache['coinglass_ok'] = True                               │
#   │  on exception: _alert_if_new(exc) [rate-limited, 5min window]           │
#   └─────────────────────────────────────────────────────────────────────────┘

import asyncio
import logging
import time

from app.config import settings
from app.db.database import get_db
from app.risk.engine import is_bot_paused, is_kill_switch_active

logger = logging.getLogger(__name__)
_running = False
_health_cache: dict = {"coinglass_ok": None, "hyperliquid_ok": None}
_last_prune_at: float = 0.0
_last_alert: dict = {}

SIGNAL_EXPIRY_HOURS = 1  # 'new' signals older than this are auto-expired


async def _alert_if_new(exc: Exception) -> None:
    """Send Telegram alert for loop exceptions, rate-limited to once per 5 minutes per error type."""
    from app.bot.handlers import send_message
    key = f"{type(exc).__name__}:{str(exc)[:80]}"
    now = time.time()
    if now - _last_alert.get(key, 0) > 300:
        _last_alert[key] = now
        await send_message(f"⚠️ Background loop error: {type(exc).__name__}: {str(exc)[:200]}")


def _update_dry_run_pnl(symbol: str, current_price: float) -> None:
    """Recalculate unrealized PnL for any open dry-run position using the latest price."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, size, entry_price FROM positions_snapshot WHERE symbol = ? AND mode = 'dry_run'",
            (symbol,),
        ).fetchone()
        if row and row["entry_price"]:
            pnl = (current_price - row["entry_price"]) * row["size"]
            conn.execute(
                "UPDATE positions_snapshot SET unrealized_pnl = ? WHERE id = ?",
                (pnl, row["id"]),
            )


def _check_signal_outcomes(symbol: str, current_price: float) -> None:
    """
    For each horizon (1h, 4h, 24h), find acted-on signals for this symbol
    that have passed the horizon boundary and have no outcome row yet.
    Records direction_correct and pct_move.
    """
    from datetime import datetime, timedelta, timezone
    HORIZON_DELTAS = {
        "1h":  timedelta(hours=1),
        "4h":  timedelta(hours=4),
        "24h": timedelta(hours=24),
    }
    now = datetime.now(timezone.utc)

    with get_db() as conn:
        for horizon, delta in HORIZON_DELTAS.items():
            # Use the same format as SQLite's DEFAULT CURRENT_TIMESTAMP ("YYYY-MM-DD HH:MM:SS")
            # so string comparison in the query is consistent with production rows.
            cutoff = (now - delta).strftime("%Y-%m-%d %H:%M:%S")
            rows = conn.execute(
                """
                SELECT id, direction, price_at_signal
                FROM signals
                WHERE symbol = ?
                  AND status IN ('executed', 'approved')
                  AND price_at_signal IS NOT NULL
                  AND created_at <= ?
                  AND NOT EXISTS (
                      SELECT 1 FROM signal_outcomes
                      WHERE signal_id = signals.id AND horizon = ?
                  )
                """,
                (symbol, cutoff, horizon),
            ).fetchall()

            for row in rows:
                pct_move = (current_price - row["price_at_signal"]) / row["price_at_signal"]
                correct = (
                    1 if (row["direction"] == "long" and pct_move > 0)
                    or (row["direction"] == "short" and pct_move < 0)
                    else 0
                )
                conn.execute(
                    "INSERT OR IGNORE INTO signal_outcomes "
                    "(signal_id, horizon, price_at_check, pct_move, direction_correct) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (row["id"], horizon, current_price, pct_move, correct),
                )


def _prune_old_features() -> None:
    """Delete market_features rows older than 7 days."""
    try:
        with get_db() as conn:
            conn.execute(
                "DELETE FROM market_features WHERE captured_at < datetime('now', '-7 days')"
            )
        logger.info("Pruned old market_features rows")
    except Exception as exc:
        logger.error(f"Failed to prune market_features: {exc}")


def _expire_stale_signals() -> None:
    """Mark 'new' signals older than SIGNAL_EXPIRY_HOURS as 'expired'.

    Called unconditionally on each market_data_loop() tick — outside the
    kill switch / paused guard so signals expire even when trading is paused.
    Those states are exactly when stale signals accumulate most.
    """
    try:
        with get_db() as conn:
            cur = conn.execute(
                "UPDATE signals SET status = 'expired'"
                " WHERE status = 'new'"
                " AND created_at < datetime('now', ?)",
                (f"-{SIGNAL_EXPIRY_HOURS} hours",),
            )
        if cur.rowcount:
            logger.info(f"Expired {cur.rowcount} stale signal(s)")
        else:
            logger.debug("_expire_stale_signals: no stale signals")
    except Exception as exc:
        logger.error(f"Failed to expire stale signals: {exc}")


async def market_data_loop() -> None:
    from app.bot.handlers import send_signal_alert
    from app.integrations.coinglass.client import get_market_snapshot
    from app.strategy.features import build_features
    from app.strategy.regime import classify_regime
    from app.strategy.engine import run_strategy, save_signal

    logger.info("Market data loop started")
    while _running:
        try:
            _expire_stale_signals()
            if not is_kill_switch_active() and not is_bot_paused() and settings.coinglass_configured:
                global _last_prune_at
                now_ts = time.time()
                if now_ts - _last_prune_at > 86400:
                    _prune_old_features()
                    _last_prune_at = now_ts

                for symbol in settings.allowed_symbols_list:
                    try:
                        market_data = await get_market_snapshot(symbol)
                        features    = build_features(market_data)
                        regime      = classify_regime(features)
                        _save_features(features, regime.regime.value)
                        logger.info(
                            f"{symbol}: regime={regime.regime.value} "
                            f"funding={features.funding_rate} "
                            f"oi_1h={features.oi_change_1h_pct} "
                            f"taker_1h={features.taker_buy_ratio_1h}"
                        )
                        if market_data.price:
                            _update_dry_run_pnl(symbol, market_data.price)
                            _check_signal_outcomes(symbol, market_data.price)
                        signal = run_strategy(features)
                        if signal:
                            signal_id = save_signal(signal, price=market_data.price)
                            signal.id = signal_id
                            await send_signal_alert(signal)
                        _health_cache["coinglass_ok"] = True
                    except Exception as exc:
                        logger.error(f"Strategy error for {symbol}: {exc}")
                        await _alert_if_new(exc)
        except Exception as exc:
            logger.error(f"Market data loop error: {exc}")
            await _alert_if_new(exc)
            _health_cache["coinglass_ok"] = False
        await asyncio.sleep(settings.coinglass_poll_interval)


def _save_features(features, regime: str) -> None:
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO market_features
                (symbol, funding_rate, oi_usd, oi_change_1h_pct, oi_change_4h_pct,
                 taker_buy_ratio_1h, taker_buy_ratio_4h, long_liq_1h_usd, short_liq_1h_usd, regime)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                features.symbol, features.funding_rate, features.oi_usd,
                features.oi_change_1h_pct, features.oi_change_4h_pct,
                features.taker_buy_ratio_1h, features.taker_buy_ratio_4h,
                features.long_liq_1h_usd, features.short_liq_1h_usd,
                regime,
            ),
        )


async def positions_loop() -> None:
    from app.integrations.hyperliquid.client import get_positions

    logger.info("Positions loop started")
    while _running:
        try:
            if settings.hyperliquid_configured:
                positions = await get_positions()
                with get_db() as conn:
                    conn.execute("DELETE FROM positions_snapshot WHERE mode = 'live'")
                    for p in positions:
                        conn.execute(
                            "INSERT INTO positions_snapshot (symbol, size, entry_price, unrealized_pnl, mode) VALUES (?, ?, ?, ?, 'live')",
                            (p["symbol"], p["size"], p["entry_price"], p.get("unrealized_pnl")),
                        )
                _health_cache["hyperliquid_ok"] = True
        except Exception as exc:
            logger.error(f"Positions loop error: {exc}")
            await _alert_if_new(exc)
            _health_cache["hyperliquid_ok"] = False
        await asyncio.sleep(settings.hyperliquid_poll_interval)


async def start_background_tasks() -> None:
    global _running
    _running = True
    asyncio.create_task(market_data_loop())
    asyncio.create_task(positions_loop())
    logger.info("Background tasks started")


async def stop_background_tasks() -> None:
    global _running
    _running = False
    logger.info("Background tasks stopped")

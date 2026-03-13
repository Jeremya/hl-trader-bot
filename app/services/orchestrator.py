"""
Background orchestration service.
market_data_loop: CoinGlass poll → build_features → run_strategy → alert
positions_loop:   Hyperliquid position snapshot refresh
"""

import asyncio
import logging

from app.config import settings
from app.db.database import get_db
from app.risk.engine import is_bot_paused, is_kill_switch_active

logger = logging.getLogger(__name__)
_running = False


async def market_data_loop() -> None:
    from app.bot.handlers import send_signal_alert
    from app.integrations.coinglass.client import get_market_snapshot
    from app.strategy.features import build_features
    from app.strategy.regime import classify_regime
    from app.strategy.engine import run_strategy, save_signal

    logger.info("Market data loop started")
    while _running:
        try:
            if not is_kill_switch_active() and not is_bot_paused() and settings.coinglass_configured:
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
                        signal = run_strategy(features)
                        if signal:
                            signal_id = save_signal(signal)
                            signal.id = signal_id
                            await send_signal_alert(signal)
                    except Exception as exc:
                        logger.error(f"Strategy error for {symbol}: {exc}")
        except Exception as exc:
            logger.error(f"Market data loop error: {exc}")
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
        except Exception as exc:
            logger.error(f"Positions loop error: {exc}")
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

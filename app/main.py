"""
Trading assistant - main application entry point.

Start with:
    python app/main.py
    or
    make run
"""

import logging
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.bot.handlers import setup_bot
from app.config import settings
from app.db.database import init_db, log_event
from app.services.orchestrator import start_background_tasks, stop_background_tasks

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Startup / shutdown
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.is_live:
        from app.integrations.hyperliquid.client import live_execution_ready

        if not live_execution_ready():
            raise RuntimeError(
                "TRADING_MODE=live is not supported yet: Hyperliquid live order signing is not implemented."
            )

    logger.info("=" * 60)
    logger.info("Trading assistant starting")
    logger.info(f"Mode: {settings.trading_mode}")
    logger.info(f"CoinGlass: {'✓' if settings.coinglass_configured else '✗ not configured'}")
    logger.info(f"Hyperliquid: {'✓' if settings.hyperliquid_configured else '✗ not configured'}")
    logger.info(f"Telegram: {'✓' if settings.telegram_configured else '✗ not configured'}")
    logger.info("=" * 60)

    init_db()
    log_event("system_start", "Trading assistant started", {"mode": settings.trading_mode})

    # Telegram bot
    bot_app = setup_bot()
    if bot_app:
        await bot_app.initialize()
        await bot_app.start()
        await bot_app.updater.start_polling()
        logger.info("Telegram bot polling started")

    await start_background_tasks()

    yield  # --- app is running ---

    logger.info("Shutting down…")
    await stop_background_tasks()

    if bot_app:
        await bot_app.updater.stop()
        await bot_app.stop()
        await bot_app.shutdown()

    log_event("system_stop", "Trading assistant stopped")
    logger.info("Shutdown complete")


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Trading Assistant",
    description="Minimal crypto trading assistant",
    lifespan=lifespan,
)

app.mount("/static", StaticFiles(directory="app/static"), name="static")
app.include_router(router)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import subprocess, sys
    subprocess.run([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"])

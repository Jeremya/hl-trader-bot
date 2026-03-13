"""Application configuration via pydantic-settings and .env file."""

from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # API credentials
    coinglass_api_key: str = ""
    hyperliquid_private_key: str = ""
    hyperliquid_address: str = ""

    # Telegram
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Trading mode: "dry_run" or "live"
    trading_mode: str = "dry_run"
    auto_execute: bool = False

    # Risk defaults
    max_position_size_usd: float = 1000.0
    max_leverage: float = 5.0
    max_daily_loss_usd: float = 200.0
    max_concurrent_positions: int = 3
    per_trade_risk_pct: float = 1.0
    cooldown_minutes_after_stop: int = 60

    # Comma-separated symbol list (e.g. "BTC,ETH,SOL")
    allowed_symbols: str = "BTC,ETH,SOL"

    # Polling intervals in seconds
    coinglass_poll_interval: int = 60
    hyperliquid_poll_interval: int = 30

    # Database
    database_path: str = "trading.db"

    @property
    def allowed_symbols_list(self) -> List[str]:
        return [s.strip().upper() for s in self.allowed_symbols.split(",") if s.strip()]

    @property
    def is_live(self) -> bool:
        return self.trading_mode == "live"

    @property
    def coinglass_configured(self) -> bool:
        return bool(self.coinglass_api_key)

    @property
    def hyperliquid_configured(self) -> bool:
        return bool(self.hyperliquid_private_key and self.hyperliquid_address)

    @property
    def telegram_configured(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)


settings = Settings()

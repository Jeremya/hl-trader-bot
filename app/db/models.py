"""Internal Pydantic data models shared across modules."""

from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel


class Signal(BaseModel):
    id: Optional[int] = None
    symbol: str
    direction: str
    confidence: float
    reasoning: str
    strategy_type: str = "unknown"
    regime: str = "unknown"
    invalidation_price: Optional[float] = None
    take_profit_idea: Optional[float] = None
    suggested_size: Optional[float] = None
    status: str = "new"
    created_at: Optional[datetime] = None


class TradePreview(BaseModel):
    id: Optional[int] = None
    signal_id: Optional[int] = None
    symbol: str
    side: str
    size: float
    price: Optional[float] = None
    mode: str
    risk_check_passed: bool
    risk_notes: Optional[str] = None
    approval_status: str = "pending"
    created_at: Optional[datetime] = None


class Order(BaseModel):
    id: Optional[int] = None
    preview_id: Optional[int] = None
    symbol: str
    side: str
    size: float
    price: Optional[float] = None
    mode: str
    exchange_order_id: Optional[str] = None
    status: str
    error_message: Optional[str] = None
    created_at: Optional[datetime] = None


class PositionSnapshot(BaseModel):
    id: Optional[int] = None
    symbol: str
    size: float
    entry_price: float
    unrealized_pnl: Optional[float] = None
    mode: str
    captured_at: Optional[datetime] = None


class MarketData(BaseModel):
    """Normalised market data returned by the CoinGlass integration."""
    symbol: str
    timestamp: Optional[datetime] = None
    price: Optional[float] = None
    funding_rate: Optional[float] = None
    open_interest: Optional[float] = None
    open_interest_change_pct: Optional[float] = None
    oi_change_4h_pct: Optional[float] = None
    taker_buy_volume: Optional[float] = None
    taker_sell_volume: Optional[float] = None
    taker_buy_volume_4h: Optional[float] = None
    taker_sell_volume_4h: Optional[float] = None
    long_liq_1h_usd: Optional[float] = None
    short_liq_1h_usd: Optional[float] = None
    liquidation_usd: Optional[float] = None  # kept for backward compat
    is_stale: bool = False


class MarketFeatures(BaseModel):
    """Computed features ready for regime + strategy modules. Built from MarketData."""
    symbol: str
    timestamp: datetime
    funding_rate: Optional[float] = None
    oi_usd: Optional[float] = None
    oi_change_1h_pct: Optional[float] = None
    oi_change_4h_pct: Optional[float] = None
    taker_buy_ratio_1h: Optional[float] = None
    taker_buy_ratio_4h: Optional[float] = None
    long_liq_1h_usd: Optional[float] = None
    short_liq_1h_usd: Optional[float] = None
    is_stale: bool = False

    @property
    def total_liq_usd(self) -> float:
        return (self.long_liq_1h_usd or 0) + (self.short_liq_1h_usd or 0)

    @property
    def has_liq_data(self) -> bool:
        return self.long_liq_1h_usd is not None

    @property
    def has_trend_data(self) -> bool:
        """True when we have at least one OI timeframe. Taker data is optional."""
        return self.oi_change_1h_pct is not None or self.oi_change_4h_pct is not None

    @property
    def dominant_liq_side(self) -> Optional[str]:
        l = self.long_liq_1h_usd or 0
        s = self.short_liq_1h_usd or 0
        if l == 0 and s == 0:
            return None
        return "long" if l >= s else "short"


class RiskCheckResult(BaseModel):
    passed: bool = True
    notes: List[str] = []

    def add_failure(self, reason: str) -> None:
        self.passed = False
        self.notes.append(reason)


@dataclass
class SignalOutcome:
    signal_id: int
    horizon: str
    price_at_check: Optional[float] = None
    pct_move: Optional[float] = None
    direction_correct: Optional[int] = None
    checked_at: Optional[str] = None

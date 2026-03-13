"""
CoinGlass API v4 client.
Thin integration layer. No strategy logic here.
Docs: https://docs.coinglass.com/reference
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx

from app.config import settings
from app.db.models import MarketData

logger = logging.getLogger(__name__)

BASE_URL = "https://open-api-v4.coinglass.com/api"
DEFAULT_EXCHANGE = getattr(settings, "coinglass_exchange", "Binance")
_liquidation_endpoint_available: bool = True
_ENDPOINT_NOT_FOUND = object()


async def _get(
    endpoint: str,
    params: Optional[dict] = None,
    *,
    quiet_404: bool = False,
) -> Optional[Any] | object:
    if not settings.coinglass_configured:
        return None
    headers = {"CG-API-KEY": settings.coinglass_api_key}
    url = f"{BASE_URL}{endpoint}"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(url, headers=headers, params=params or {})
            response.raise_for_status()
            body = response.json()
        code = body.get("code")
        if str(code) == "0":
            return body.get("data")
        logger.warning(f"CoinGlass error on {endpoint}: {body.get('msg')} (code={body.get('code')})")
        return None
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == 404 and quiet_404:
            logger.info(f"CoinGlass endpoint unavailable (404): {endpoint}")
            return _ENDPOINT_NOT_FOUND
        logger.error(f"CoinGlass HTTP {status} on {endpoint}: {exc.response.text[:200]}")
        return None
    except Exception as exc:
        logger.error(f"CoinGlass request failed ({endpoint}): {exc}")
        return None


async def get_funding_rate(symbol: str) -> Optional[float]:
    data = await _get(
        "/futures/funding-rate/history",
        {"exchange": DEFAULT_EXCHANGE, "symbol": f"{symbol}USDT", "interval": "h8", "limit": 1},
    )
    return _extract_close(data)


async def get_open_interest(symbol: str, interval: str = "h1", limit: int = 2) -> Optional[List]:
    data = await _get(
        "/futures/open-interest/history",
        {"exchange": DEFAULT_EXCHANGE, "symbol": f"{symbol}USDT", "interval": interval, "limit": limit},
    )
    return data if isinstance(data, list) else None


async def get_taker_volume(symbol: str, interval: str = "h1", limit: int = 1) -> Optional[List]:
    data = await _get(
        "/futures/taker-buy-sell-volume/history",
        {"exchange": DEFAULT_EXCHANGE, "symbol": f"{symbol}USDT", "interval": interval, "limit": limit},
    )
    return data if isinstance(data, list) else None


async def get_liquidations(symbol: str) -> Optional[Dict]:
    """Best-effort liquidation fetch. Degrades gracefully if endpoint unavailable."""
    global _liquidation_endpoint_available
    if not _liquidation_endpoint_available:
        return None

    data = await _get(
        "/futures/liquidation/aggregated-history",
        {"exchange": DEFAULT_EXCHANGE, "symbol": f"{symbol}USDT", "interval": "h1", "limit": 1},
        quiet_404=True,
    )
    if data is _ENDPOINT_NOT_FOUND:
        _liquidation_endpoint_available = False
        return None
    if not data:
        return None
    if isinstance(data, list) and data:
        row = data[-1]
        return row if isinstance(row, dict) else None
    if isinstance(data, dict):
        return data
    return None


async def get_market_snapshot(symbol: str) -> MarketData:
    """Fetch full market snapshot: funding, 1h+4h OI, 1h+4h taker, liquidations."""
    market = MarketData(symbol=symbol, timestamp=datetime.now(timezone.utc))

    market.funding_rate = await get_funding_rate(symbol)

    # 1h OI, fallback to h4 for lower-tier plans.
    oi_1h = await get_open_interest(symbol, "h1", 3)
    oi_used = oi_1h
    if not oi_used or len(oi_used) < 2:
        oi_used = await get_open_interest(symbol, "h4", 3)
        if oi_used:
            logger.info(f"{symbol}: using h4 open-interest as fallback for trend features")
    if oi_used and len(oi_used) >= 2:
        latest = _oi_value(oi_used[-1]) or 0
        prev = _oi_value(oi_used[-2]) or 0
        market.open_interest = latest
        if prev > 0:
            market.open_interest_change_pct = ((latest - prev) / prev) * 100

    # 4h OI (explicit)
    oi_4h = await get_open_interest(symbol, "h4", 2)
    if oi_4h and len(oi_4h) >= 2:
        l4 = _oi_value(oi_4h[-1]) or 0
        p4 = _oi_value(oi_4h[-2]) or 0
        if p4 > 0:
            market.oi_change_4h_pct = ((l4 - p4) / p4) * 100

    # 1h taker, fallback to h4 for lower-tier plans.
    t1h = await get_taker_volume(symbol, "h1", 1)
    t1h_used = t1h
    if not t1h_used:
        t1h_used = await get_taker_volume(symbol, "h4", 1)
        if t1h_used:
            logger.info(f"{symbol}: using h4 taker volume as fallback for trend features")
    if t1h_used:
        row = t1h_used[-1]
        if isinstance(row, dict):
            market.taker_buy_volume = _safe_float(_pick(
                row,
                "buyVolume", "buy", "takerBuyVolume", "longVolume", "buy_vol", "taker_buy_volume", "buy_volume",
                "buyVolumeUsd", "taker_buy_volume_usd",
            ))
            market.taker_sell_volume = _safe_float(_pick(
                row,
                "sellVolume", "sell", "takerSellVolume", "shortVolume", "sell_vol", "taker_sell_volume", "sell_volume",
                "sellVolumeUsd", "taker_sell_volume_usd",
            ))
            if market.taker_buy_volume is None:
                logger.debug(f"Taker row keys for {symbol}: {list(row.keys())}")

    # 4h taker
    t4h = await get_taker_volume(symbol, "h4", 1)
    if t4h:
        row = t4h[-1]
        if isinstance(row, dict):
            market.taker_buy_volume_4h = _safe_float(_pick(
                row,
                "buyVolume", "buy", "takerBuyVolume", "longVolume", "buy_vol", "taker_buy_volume", "buy_volume",
                "buyVolumeUsd", "taker_buy_volume_usd",
            ))
            market.taker_sell_volume_4h = _safe_float(_pick(
                row,
                "sellVolume", "sell", "takerSellVolume", "shortVolume", "sell_vol", "taker_sell_volume", "sell_volume",
                "sellVolumeUsd", "taker_sell_volume_usd",
            ))

    # Liquidations
    liq = await get_liquidations(symbol)
    if liq and isinstance(liq, dict):
        market.long_liq_1h_usd  = _safe_float(liq.get("longLiquidationUsd") or liq.get("longLiq") or liq.get("buyLiquidationUsd"))
        market.short_liq_1h_usd = _safe_float(liq.get("shortLiquidationUsd") or liq.get("shortLiq") or liq.get("sellLiquidationUsd"))

    return market


async def health_check() -> bool:
    data = await _get(
        "/futures/funding-rate/history",
        {"exchange": DEFAULT_EXCHANGE, "symbol": "BTCUSDT", "interval": "h8", "limit": 1},
    )
    return data is not None


def _extract_close(data: Any) -> Optional[float]:
    if isinstance(data, list) and data:
        row = data[-1]
        if isinstance(row, list):
            return _safe_float(row[4])
        if isinstance(row, dict):
            return _safe_float(row.get("c") or row.get("close") or row.get("fundingRate"))
    if isinstance(data, dict):
        return _safe_float(data.get("c") or data.get("close") or data.get("fundingRate"))
    return None


def _oi_value(row: Any) -> Optional[float]:
    if isinstance(row, list):
        return _safe_float(row[4])
    if isinstance(row, dict):
        return _safe_float(
            row.get("c")
            or row.get("close")
            or row.get("openInterest")
            or row.get("open_interest")
            or row.get("openInterestUsd")
            or row.get("open_interest_usd")
            or row.get("value")
        )
    return None


def _pick(row: dict, *keys: str) -> Optional[Any]:
    """Return the first non-None value found among the given keys."""
    for k in keys:
        v = row.get(k)
        if v is not None:
            return v
    return None


def _safe_float(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None

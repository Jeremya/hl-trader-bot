"""
Hyperliquid API client.

Thin integration layer for account reads and order placement.
No strategy or risk logic lives here.

Info endpoint (public + authenticated reads): https://api.hyperliquid.xyz/info
Exchange endpoint (order placement): https://api.hyperliquid.xyz/exchange
"""

import logging
from typing import Any, Dict, List, Optional

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

INFO_URL = "https://api.hyperliquid.xyz/info"
EXCHANGE_URL = "https://api.hyperliquid.xyz/exchange"
LIVE_ORDER_EXECUTION_IMPLEMENTED = False


async def _info(payload: dict) -> Optional[Any]:
    """POST to the Hyperliquid info endpoint."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(INFO_URL, json=payload)
            response.raise_for_status()
            return response.json()
    except httpx.HTTPStatusError as exc:
        logger.error(f"Hyperliquid info HTTP {exc.response.status_code}")
        return None
    except Exception as exc:
        logger.error(f"Hyperliquid info request failed: {exc}")
        return None


async def get_account_state() -> Optional[Dict]:
    """Fetch full account state for the configured wallet address."""
    if not settings.hyperliquid_address:
        return None
    return await _info({"type": "clearinghouseState", "user": settings.hyperliquid_address})


async def get_positions() -> List[Dict]:
    """Return open positions as a list of plain dicts."""
    state = await get_account_state()
    if not state:
        return []

    positions = []
    for asset_pos in state.get("assetPositions", []):
        pos = asset_pos.get("position", {})
        size = _safe_float(pos.get("szi")) or 0.0
        if abs(size) > 0:
            positions.append(
                {
                    "symbol": pos.get("coin", ""),
                    "size": size,
                    "entry_price": _safe_float(pos.get("entryPx")) or 0.0,
                    "unrealized_pnl": _safe_float(pos.get("unrealizedPnl")) or 0.0,
                    "leverage": pos.get("leverage", {}),
                }
            )
    return positions


async def get_open_orders() -> List[Dict]:
    """Return open orders for the configured wallet."""
    if not settings.hyperliquid_address:
        return []
    data = await _info({"type": "openOrders", "user": settings.hyperliquid_address})
    if isinstance(data, list):
        return data
    return []


async def get_portfolio_summary() -> Optional[Dict]:
    """Return equity, margin used, and withdrawable balance."""
    state = await get_account_state()
    if not state:
        return None
    margin = state.get("marginSummary", {})
    return {
        "equity": _safe_float(margin.get("accountValue")) or 0.0,
        "total_margin_used": _safe_float(margin.get("totalMarginUsed")) or 0.0,
        "withdrawable": _safe_float(margin.get("withdrawable")) or 0.0,
    }


async def place_order(
    symbol: str,
    side: str,
    size: float,
    price: Optional[float] = None,
) -> Dict:
    """
    Place an order on Hyperliquid.

    NOTE: Requires EIP-712 signing of the order action.
    This stub raises NotImplementedError until signing is wired up.
    Live execution MUST go through the execution engine which checks risk + approval first.
    """
    if not settings.is_live:
        raise RuntimeError("place_order called in dry_run mode – this should never happen")

    if not settings.hyperliquid_configured:
        raise RuntimeError("Hyperliquid credentials not configured")

    # TODO: implement EIP-712 order signing
    # See: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/exchange-endpoint
    raise NotImplementedError(
        "Live order signing not yet implemented. "
        "Integrate eth_account / hyperliquid-python-sdk for Phase 4."
    )


async def get_mid_price(symbol: str) -> Optional[float]:
    """Return the current mid price for a symbol (e.g. 'ETH'). Public endpoint, no auth needed."""
    data = await _info({"type": "allMids"})
    if isinstance(data, dict):
        return _safe_float(data.get(symbol))
    return None


async def health_check() -> bool:
    """Return True if the Hyperliquid API is reachable."""
    data = await _info({"type": "meta"})
    return data is not None


def live_execution_ready() -> bool:
    """Whether real signed order placement is implemented in this client."""
    return LIVE_ORDER_EXECUTION_IMPLEMENTED


def _safe_float(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None

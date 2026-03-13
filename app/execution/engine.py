"""
Execution engine – builds order previews and executes trades.

Dry-run (default): simulates trades, stores them, sends previews.
Live: only runs after risk checks + approval + explicit config opt-in.
"""

import logging

from app.config import settings
from app.db.database import get_db, log_event
from app.db.models import Order, Signal, TradePreview
from app.risk.engine import check_trade

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Preview
# ---------------------------------------------------------------------------

def build_preview(signal: Signal, price: float | None = None) -> TradePreview:
    """
    Build a TradePreview from a Signal.

    Runs risk checks and embeds the result. The preview is NOT persisted here –
    call save_preview() to store it.
    """
    size = signal.suggested_size or (settings.max_position_size_usd * 0.1)
    side = "buy" if signal.direction == "long" else "sell"

    risk_result = check_trade(signal, size)

    return TradePreview(
        signal_id=signal.id,
        symbol=signal.symbol,
        side=side,
        size=size,
        price=price,
        mode=settings.trading_mode,
        risk_check_passed=risk_result.passed,
        risk_notes="; ".join(risk_result.notes) if risk_result.notes else None,
    )


def save_preview(preview: TradePreview) -> int:
    """Persist a TradePreview and return its row id."""
    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO trade_previews
                (signal_id, symbol, side, size, price, mode,
                 risk_check_passed, risk_notes, approval_status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                preview.signal_id,
                preview.symbol,
                preview.side,
                preview.size,
                preview.price,
                preview.mode,
                int(preview.risk_check_passed),
                preview.risk_notes,
                preview.approval_status,
            ),
        )
        preview_id = cursor.lastrowid

    log_event(
        "preview_created",
        f"Preview: {preview.symbol} {preview.side} size={preview.size:.2f}",
        {"preview_id": preview_id, "risk_passed": preview.risk_check_passed},
    )
    return preview_id


# ---------------------------------------------------------------------------
# Dry-run execution
# ---------------------------------------------------------------------------

def execute_dry_run(preview_id: int) -> Order:
    """Simulate an order. No real trades are placed."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM trade_previews WHERE id = ?", (preview_id,)
        ).fetchone()

    if not row:
        raise ValueError(f"Preview {preview_id} not found")

    order = Order(
        preview_id=preview_id,
        symbol=row["symbol"],
        side=row["side"],
        size=row["size"],
        price=row["price"],
        mode="dry_run",
        status="simulated",
    )

    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO orders (preview_id, symbol, side, size, price, mode, status)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                order.preview_id,
                order.symbol,
                order.side,
                order.size,
                order.price,
                order.mode,
                order.status,
            ),
        )
        order.id = cursor.lastrowid

    _update_dry_run_position(order)

    log_event(
        "order_simulated",
        f"Dry-run: {order.side} {order.size:.4f} {order.symbol}",
        {"order_id": order.id},
    )
    logger.info(f"Dry-run order simulated: {order.side} {order.size} {order.symbol}")
    return order


def _update_dry_run_position(order: Order) -> None:
    """
    Maintain a net dry-run position per symbol so risk checks can enforce
    max_concurrent_positions in simulation mode.
    """
    delta = order.size if order.side == "buy" else -order.size

    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, size, entry_price
            FROM positions_snapshot
            WHERE symbol = ? AND mode = 'dry_run'
            ORDER BY id ASC
            """,
            (order.symbol,),
        ).fetchall()

        current_size = sum((r["size"] for r in rows), 0.0)
        new_size = current_size + delta
        keep_id = rows[0]["id"] if rows else None
        current_entry = rows[0]["entry_price"] if rows else 0.0
        new_entry = order.price if order.price is not None else current_entry

        if abs(new_size) < 1e-9:
            conn.execute(
                "DELETE FROM positions_snapshot WHERE symbol = ? AND mode = 'dry_run'",
                (order.symbol,),
            )
            return

        if keep_id is None:
            conn.execute(
                """
                INSERT INTO positions_snapshot (symbol, size, entry_price, unrealized_pnl, mode)
                VALUES (?, ?, ?, ?, 'dry_run')
                """,
                (order.symbol, new_size, new_entry, 0.0),
            )
            return

        conn.execute(
            """
            UPDATE positions_snapshot
            SET size = ?, entry_price = ?, unrealized_pnl = ?
            WHERE id = ?
            """,
            (new_size, new_entry, 0.0, keep_id),
        )
        conn.execute(
            """
            DELETE FROM positions_snapshot
            WHERE symbol = ? AND mode = 'dry_run' AND id != ?
            """,
            (order.symbol, keep_id),
        )


# ---------------------------------------------------------------------------
# Live execution
# ---------------------------------------------------------------------------

async def execute_live(preview_id: int) -> Order:
    """
    Execute a real order on Hyperliquid.

    Guards:
    - trading mode must be 'live'
    - Hyperliquid must be configured
    - risk check must have passed
    - approval_status must be 'approved'
    """
    from app.integrations.hyperliquid.client import place_order

    if not settings.is_live:
        raise RuntimeError("Cannot execute live order: mode is dry_run")

    if not settings.hyperliquid_configured:
        raise RuntimeError("Cannot execute live order: Hyperliquid credentials missing")

    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM trade_previews WHERE id = ?", (preview_id,)
        ).fetchone()

    if not row:
        raise ValueError(f"Preview {preview_id} not found")

    if not row["risk_check_passed"]:
        raise RuntimeError(f"Risk check failed: {row['risk_notes']}")

    if row["approval_status"] != "approved":
        raise RuntimeError(f"Not approved (status={row['approval_status']})")

    try:
        result = await place_order(row["symbol"], row["side"], row["size"], row["price"])
        order = Order(
            preview_id=preview_id,
            symbol=row["symbol"],
            side=row["side"],
            size=row["size"],
            price=row["price"],
            mode="live",
            exchange_order_id=result.get("order_id"),
            status="filled",
        )
        log_event("order_executed", f"Live: {order.side} {order.size} {order.symbol}")
    except Exception as exc:
        order = Order(
            preview_id=preview_id,
            symbol=row["symbol"],
            side=row["side"],
            size=row["size"],
            price=row["price"],
            mode="live",
            status="failed",
            error_message=str(exc),
        )
        log_event("order_failed", f"Live order failed: {exc}")
        logger.error(f"Live order failed: {exc}")

    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO orders
                (preview_id, symbol, side, size, price, mode,
                 exchange_order_id, status, error_message)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                order.preview_id,
                order.symbol,
                order.side,
                order.size,
                order.price,
                order.mode,
                order.exchange_order_id,
                order.status,
                order.error_message,
            ),
        )
        order.id = cursor.lastrowid

    return order

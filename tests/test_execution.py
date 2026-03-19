"""Tests for execution engine safety paths."""

import pytest

from app.db.models import Signal, TradePreview
from app.execution.engine import build_preview, execute_dry_run, save_preview
from app.strategy.engine import save_signal


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def signal(symbol="BTC", direction="long", confidence=70.0, suggested_size=None) -> Signal:
    sig = Signal(
        symbol=symbol,
        direction=direction,
        confidence=confidence,
        reasoning="test",
        suggested_size=suggested_size,
    )
    sig_id = save_signal(sig)
    sig.id = sig_id
    return sig


# ---------------------------------------------------------------------------
# build_preview
# ---------------------------------------------------------------------------

def test_build_preview_dry_run_mode():
    """Preview should inherit the current trading mode."""
    from app.config import settings
    assert settings.trading_mode == "dry_run"  # default

    preview = build_preview(signal())
    assert preview.mode == "dry_run"


def test_build_preview_side_matches_direction():
    buy_preview = build_preview(signal(direction="long"))
    assert buy_preview.side == "buy"

    sell_preview = build_preview(signal(direction="short"))
    assert sell_preview.side == "sell"


def test_build_preview_embeds_risk_result():
    """Risk result should be embedded – blocked symbols must fail."""
    preview = build_preview(signal(symbol="BONK"))  # not in allowlist
    assert not preview.risk_check_passed
    assert preview.risk_notes  # non-empty explanation


def test_build_preview_valid_signal_passes_risk():
    from app.risk import engine as risk
    risk._kill_switch_active = False
    risk._bot_paused = False

    preview = build_preview(signal(symbol="BTC"))
    assert preview.risk_check_passed
    assert not preview.risk_notes


def test_live_order_blocked_in_dry_run(tmp_path, monkeypatch):
    """execute_live must raise if mode is dry_run."""
    from app.execution.engine import execute_live
    import asyncio
    import pytest

    async def run():
        await execute_live(999)

    with pytest.raises(RuntimeError, match="dry_run"):
        asyncio.get_event_loop().run_until_complete(run())


def test_execute_dry_run_updates_positions_snapshot():
    from app.db.database import get_db

    long_preview_id = save_preview(build_preview(signal(symbol="BTC", direction="long", suggested_size=50)))
    execute_dry_run(long_preview_id)

    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM positions_snapshot WHERE mode = 'dry_run' AND symbol = 'BTC'"
        ).fetchone()
    assert row is not None
    assert row["size"] == pytest.approx(50.0)

    short_preview_id = save_preview(build_preview(signal(symbol="BTC", direction="short", suggested_size=50)))
    execute_dry_run(short_preview_id)

    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM positions_snapshot WHERE mode = 'dry_run' AND symbol = 'BTC'"
        ).fetchone()
    assert row is None


def test_dry_run_positions_enforce_concurrent_limit(monkeypatch):
    from app.config import settings

    first_preview_id = save_preview(build_preview(signal(symbol="BTC", direction="long", suggested_size=25)))
    execute_dry_run(first_preview_id)

    monkeypatch.setattr(settings, "max_concurrent_positions", 1)
    blocked = build_preview(signal(symbol="ETH", direction="long", suggested_size=25))
    assert not blocked.risk_check_passed
    assert blocked.risk_notes is not None
    assert "Max concurrent positions reached" in blocked.risk_notes

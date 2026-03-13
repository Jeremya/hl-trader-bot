"""
Tests for the risk engine.

Focus: safety paths – every dangerous scenario must be blocked.
"""

import pytest

from app.db.models import Signal
from app.risk import engine as risk


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def signal(symbol="BTC", direction="long") -> Signal:
    return Signal(symbol=symbol, direction=direction, confidence=70, reasoning="test")


def reset():
    """Reset in-memory state between tests."""
    risk._kill_switch_active = False
    risk._bot_paused = False


# ---------------------------------------------------------------------------
# Kill switch
# ---------------------------------------------------------------------------

def test_kill_switch_blocks_immediately():
    reset()
    risk.activate_kill_switch()
    result = risk.check_trade(signal(), proposed_size=100)
    assert not result.passed
    assert any("Kill switch" in n for n in result.notes)
    reset()


def test_kill_switch_returns_without_further_checks():
    """When kill switch is on, no other checks should run."""
    reset()
    risk.activate_kill_switch()
    # Use a symbol not in allowlist AND very large size to confirm early return
    result = risk.check_trade(signal(symbol="DOGE"), proposed_size=999_999)
    assert len(result.notes) == 1   # only the kill-switch failure
    reset()


# ---------------------------------------------------------------------------
# Pause
# ---------------------------------------------------------------------------

def test_paused_bot_blocks_trade():
    reset()
    risk.pause_bot()
    result = risk.check_trade(signal(), proposed_size=100)
    assert not result.passed
    assert any("paused" in n.lower() for n in result.notes)
    reset()


def test_resume_allows_trade_again():
    reset()
    risk.pause_bot()
    risk.resume_bot()
    # With a valid symbol and small size the check should pass
    # (DB is empty so concurrent-position check should be 0)
    result = risk.check_trade(signal(symbol="BTC"), proposed_size=100)
    # We only assert it no longer blocks due to pause
    assert not any("paused" in n.lower() for n in result.notes)
    reset()


# ---------------------------------------------------------------------------
# Symbol allowlist
# ---------------------------------------------------------------------------

def test_symbol_not_in_allowlist_is_blocked():
    reset()
    result = risk.check_trade(signal(symbol="BONK"), proposed_size=100)
    assert not result.passed
    assert any("allowlist" in n for n in result.notes)
    reset()


# ---------------------------------------------------------------------------
# Position size
# ---------------------------------------------------------------------------

def test_oversized_position_is_blocked():
    reset()
    from app.config import settings
    oversized = settings.max_position_size_usd * 2
    result = risk.check_trade(signal(symbol="BTC"), proposed_size=oversized)
    assert not result.passed
    assert any("exceeds max" in n for n in result.notes)
    reset()


# ---------------------------------------------------------------------------
# State helpers
# ---------------------------------------------------------------------------

def test_activate_deactivate_kill_switch():
    reset()
    assert not risk.is_kill_switch_active()
    risk.activate_kill_switch()
    assert risk.is_kill_switch_active()
    risk.deactivate_kill_switch()
    assert not risk.is_kill_switch_active()


def test_pause_resume():
    reset()
    assert not risk.is_bot_paused()
    risk.pause_bot()
    assert risk.is_bot_paused()
    risk.resume_bot()
    assert not risk.is_bot_paused()

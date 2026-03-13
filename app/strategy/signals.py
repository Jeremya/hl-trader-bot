"""Backward-compatibility shim. Import from app.strategy.engine for new code."""
from app.strategy.engine import get_recent_signals, run_strategy, save_signal  # noqa: F401

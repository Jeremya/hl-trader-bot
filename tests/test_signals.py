"""Backward-compat test file. Main engine tests are in test_engine.py."""
from app.strategy.engine import get_recent_signals, run_strategy, save_signal  # noqa

def test_imports_work():
    assert callable(run_strategy)
    assert callable(save_signal)
    assert callable(get_recent_signals)

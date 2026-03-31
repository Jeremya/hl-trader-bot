# Regime Persistence Gate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prevent `run_strategy()` from firing signals on transient 1-2 tick regime flips by requiring 3 consecutive ticks of the same regime before a signal can fire.

**Architecture:** Add `_regime_persists(symbol, regime_value)` to `engine.py` — it opens its own DB connection (same pattern as `_has_open_position`), queries the last N `market_features` rows for the symbol, and returns `True` only if all N rows share the same regime value. A new `ACTIONABLE_REGIMES` module-level constant and gate conditional are inserted in `run_strategy()` between `classify_regime()` and `score_trend()`. Existing tests in `test_engine.py` and `test_signal_outcomes.py` that call `run_strategy()` and expect a signal must have 3 matching `market_features` rows seeded before the call.

**Tech Stack:** Python 3.11+, SQLite, pytest

---

## File Map

| File | Action | What changes |
|---|---|---|
| `app/strategy/engine.py` | Modify | Add `REGIME_PERSIST_TICKS`, `ACTIONABLE_REGIMES`, `_regime_persists()`; insert gate in `run_strategy()` |
| `tests/conftest.py` | Create | Shared `_seed_features(conn, symbol, regime, n=3)` helper used by all test files |
| `tests/test_regime_persistence.py` | Create | 6 unit tests for `_regime_persists()` + 5 integration tests for `run_strategy()` gate (includes trending_bear) |
| `tests/test_engine.py` | Modify | Seed rows in 7 existing tests that expect a signal (uses conftest helper) |
| `tests/test_signal_outcomes.py` | Modify | Seed rows in 2 existing tests that call `run_strategy()` (uses conftest helper) |

---

## Data Flow

```
market_data_loop() (orchestrator.py)
  │
  ├─ _save_features(features, regime)   ← writes current tick to market_features
  │
  └─ run_strategy(features)
       │
       ├─ _has_open_position(symbol)     ← early exit if position open
       │
       ├─ classify_regime(features)      ← returns RegimeResult
       │
       ├─ if regime in ACTIONABLE_REGIMES:
       │    _regime_persists(symbol, regime.value)
       │    │                             ← queries last 3 market_features rows
       │    │                             ← returns False → return None (gate blocks)
       │    └─ True → continue
       │
       ├─ score_trend(features, regime_result)
       ├─ score_reversal(features, regime_result)
       ├─ confidence gate
       ├─ cooldown check
       └─ return signal
```

**Key ordering guarantee:** `_save_features()` runs on line 144 of `orchestrator.py`, `run_strategy()` on line 154 — the current tick's regime IS in `market_features` when `_regime_persists()` queries it.

---

## Task 1: Shared helper + `_regime_persists()` unit tests + implementation

**Files:**
- Create: `tests/conftest.py`
- Create: `tests/test_regime_persistence.py`
- Modify: `app/strategy/engine.py`

- [ ] **Step 1: Create `tests/conftest.py` with the shared seeding helper**

Create `tests/conftest.py`:

```python
"""Shared pytest fixtures and helpers for the test suite."""
from datetime import datetime, timedelta, timezone


def _seed_features(conn, symbol: str, regime: str, n: int = 3) -> None:
    """Insert n market_features rows for symbol with the given regime.

    Rows are staggered 1 second apart ending at now(), so the n most-recent
    rows for this symbol all show `regime`. Uses strftime format
    "YYYY-MM-DD HH:MM:SS" to match DEFAULT CURRENT_TIMESTAMP in production.

    MUST be called inside `with get_db() as conn:` so the rows commit before
    _regime_persists() opens its own connection and queries them.
    """
    now = datetime.now(timezone.utc)
    for i in range(n):
        ts = (now - timedelta(seconds=n - 1 - i)).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "INSERT INTO market_features (symbol, regime, captured_at)"
            " VALUES (?, ?, ?)",
            (symbol, regime, ts),
        )
```

- [ ] **Step 2: Create the test file with 6 unit tests**

Create `tests/test_regime_persistence.py`:

```python
"""Tests for _regime_persists() and the run_strategy() persistence gate."""
import pytest
from datetime import datetime, timedelta, timezone

from app.db.models import MarketFeatures
from conftest import _seed_features


# ---------------------------------------------------------------------------
# Unit tests for _regime_persists()
# ---------------------------------------------------------------------------

def test_persists_returns_true(tmp_path, monkeypatch):
    """3 rows, all trending_bull → True."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import _regime_persists

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull", 3)

    assert _regime_persists("BTC", "trending_bull") is True


def test_persists_returns_false_mixed(tmp_path, monkeypatch):
    """Middle row is a different regime → False."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import _regime_persists

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    now = datetime.now(timezone.utc)
    # Rows oldest→newest: trending_bull, range_bound, trending_bull
    # ORDER BY DESC → newest first: [trending_bull, range_bound, trending_bull]
    # Not all same → False
    rows = [
        ("trending_bull", now - timedelta(seconds=2)),
        ("range_bound",   now - timedelta(seconds=1)),
        ("trending_bull", now),
    ]
    with get_db() as conn:
        for regime, ts in rows:
            conn.execute(
                "INSERT INTO market_features (symbol, regime, captured_at)"
                " VALUES (?, ?, ?)",
                ("BTC", regime, ts.strftime("%Y-%m-%d %H:%M:%S")),
            )

    assert _regime_persists("BTC", "trending_bull") is False


def test_persists_returns_false_insufficient_rows(tmp_path, monkeypatch):
    """Only 2 rows even though both match → False (need 3)."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import _regime_persists

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull", 2)

    assert _regime_persists("BTC", "trending_bull") is False


def test_persists_returns_false_no_rows(tmp_path, monkeypatch):
    """Empty market_features for symbol → False."""
    from app.db.database import init_db
    from app.config import settings
    from app.strategy.engine import _regime_persists

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    assert _regime_persists("BTC", "trending_bull") is False


def test_persists_uses_most_recent_n_rows(tmp_path, monkeypatch):
    """5 rows in DB: oldest 2 are range_bound, newest 3 are trending_bull → True."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import _regime_persists

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    now = datetime.now(timezone.utc)
    rows = [
        ("range_bound",   now - timedelta(seconds=4)),
        ("range_bound",   now - timedelta(seconds=3)),
        ("trending_bull", now - timedelta(seconds=2)),
        ("trending_bull", now - timedelta(seconds=1)),
        ("trending_bull", now),
    ]
    with get_db() as conn:
        for regime, ts in rows:
            conn.execute(
                "INSERT INTO market_features (symbol, regime, captured_at)"
                " VALUES (?, ?, ?)",
                ("BTC", regime, ts.strftime("%Y-%m-%d %H:%M:%S")),
            )

    assert _regime_persists("BTC", "trending_bull") is True


def test_persists_different_symbol_ignored(tmp_path, monkeypatch):
    """3 ETH rows exist but BTC has none → False for BTC."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import _regime_persists

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()

    with get_db() as conn:
        _seed_features(conn, "ETH", "trending_bull", 3)

    assert _regime_persists("BTC", "trending_bull") is False
```

- [ ] **Step 3: Run tests to verify they fail**

```bash
cd /Users/jeremy/dev/trading-ralph-hl
pytest tests/test_regime_persistence.py -v 2>&1 | head -30
```

Expected: ImportError or AttributeError — `_regime_persists` does not exist yet.

- [ ] **Step 4: Add constants and `_regime_persists()` to `engine.py`**

In `app/strategy/engine.py`, add after the existing constants (after line 21):

```python
REGIME_PERSIST_TICKS = 3  # consecutive ticks required before firing a signal
ACTIONABLE_REGIMES   = frozenset({"trending_bull", "trending_bear", "squeeze_flush"})
```

Then add the function after `_has_open_position()` (after line 52):

```python
def _regime_persists(symbol: str, regime_value: str, n: int = REGIME_PERSIST_TICKS) -> bool:
    """Return True only if the last n market_features rows for symbol all show regime_value.

    Uses the same get_db() pattern as _has_open_position. Opens its own
    connection — no conn argument needed from run_strategy().

    market_data_loop() calls _save_features() before run_strategy(), so the
    current tick's regime IS already in the DB when this query runs.
    """
    with get_db() as conn:
        rows = conn.execute(
            "SELECT regime FROM market_features"
            " WHERE symbol = ? ORDER BY captured_at DESC LIMIT ?",
            (symbol, n),
        ).fetchall()
    if len(rows) < n:
        return False
    return all(row["regime"] == regime_value for row in rows)
```

- [ ] **Step 5: Run unit tests to verify they pass**

```bash
pytest tests/test_regime_persistence.py -v -k "not test_signal and not test_run and not test_squeeze and not test_non_actionable"
```

Expected: 6 PASSED.

- [ ] **Step 6: Commit**

```bash
git add app/strategy/engine.py tests/conftest.py tests/test_regime_persistence.py
git commit -m "feat: add _regime_persists() with REGIME_PERSIST_TICKS=3"
```

---

## Task 2: Gate integration in `run_strategy()` — integration tests + implementation

**Files:**
- Modify: `tests/test_regime_persistence.py` (append integration tests)
- Modify: `app/strategy/engine.py` (add gate in `run_strategy()`)

- [ ] **Step 1: Append 5 integration tests to `tests/test_regime_persistence.py`**

Append to the end of `tests/test_regime_persistence.py`:

```python
# ---------------------------------------------------------------------------
# Integration tests: persistence gate inside run_strategy()
# ---------------------------------------------------------------------------
from conftest import _seed_features  # already imported at top of file


def bull_features(symbol: str = "BTC") -> MarketFeatures:
    """Features that produce a trending_bull regime and a high-confidence signal."""
    return MarketFeatures(
        symbol=symbol,
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=4.0,
        taker_buy_ratio_1h=0.65,
        funding_rate=0.0002,
    )


def test_signal_blocked_when_regime_not_persisted(tmp_path, monkeypatch):
    """Only 2 trending_bull rows → gate blocks signal."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy import engine as eng

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()
    eng._last_signal_time.clear()

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull", 2)  # 1 short of required

    assert eng.run_strategy(bull_features("BTC")) is None


def test_signal_fires_when_regime_persists(tmp_path, monkeypatch):
    """3 trending_bull rows → gate passes, signal fires."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy import engine as eng

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()
    eng._last_signal_time.clear()

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull", 3)

    signal = eng.run_strategy(bull_features("BTC"))
    assert signal is not None
    assert signal.direction == "long"


def test_squeeze_flush_signal_blocked_when_not_persisted(tmp_path, monkeypatch):
    """squeeze_flush regime also requires persistence — only 1 row → blocked."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy import engine as eng

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()
    eng._last_signal_time.clear()

    with get_db() as conn:
        _seed_features(conn, "BTC", "squeeze_flush", 1)

    # squeeze_flush features: high OI drop + liquidation spike (reversal signal path)
    features = MarketFeatures(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=-8.0,
        taker_buy_ratio_1h=0.72,
        long_liq_1h_usd=2_500_000,
        funding_rate=0.0,
    )
    assert eng.run_strategy(features) is None


def test_trending_bear_signal_blocked_when_not_persisted(tmp_path, monkeypatch):
    """trending_bear is in ACTIONABLE_REGIMES — only 2 rows → blocked."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy import engine as eng

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()
    eng._last_signal_time.clear()

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bear", 2)

    bear = MarketFeatures(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=4.0,
        taker_buy_ratio_1h=0.35,
        funding_rate=-0.0002,
    )
    assert eng.run_strategy(bear) is None


def test_non_actionable_regime_returns_none_without_features(tmp_path, monkeypatch):
    """range_bound regime: gate is never reached, returns None without seeding."""
    from app.db.database import init_db
    from app.config import settings
    from app.strategy import engine as eng

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()
    eng._last_signal_time.clear()

    flat = MarketFeatures(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=0.2,
        taker_buy_ratio_1h=0.51,
    )
    # 0 rows in market_features — if gate ran, it would block. But range_bound
    # never reaches the gate; scoring modules return None first.
    assert eng.run_strategy(flat) is None
```

- [ ] **Step 2: Run integration tests to verify they fail**

```bash
pytest tests/test_regime_persistence.py -v -k "test_signal or test_squeeze or test_non_actionable or test_trending_bear"
```

Expected: 4–5 FAILED (gate not yet in `run_strategy`).

- [ ] **Step 3: Add the gate to `run_strategy()` in `engine.py`**

In `app/strategy/engine.py`, modify `run_strategy()`. After the `classify_regime()` call (currently line 67) and the debug log (line 68), add:

```python
    # Persistence gate: only fire if this regime has held for REGIME_PERSIST_TICKS
    # consecutive ticks. Prevents signals on transient 1-2 tick regime flips.
    if regime_result.regime.value in ACTIONABLE_REGIMES:
        if not _regime_persists(features.symbol, regime_result.regime.value):
            logger.debug(
                f"{features.symbol}: regime {regime_result.regime.value!r} "
                f"not yet persisted for {REGIME_PERSIST_TICKS} ticks"
            )
            return None
```

The full updated `run_strategy()` body (lines 63–95) should read:

```python
def run_strategy(features: MarketFeatures) -> Optional[Signal]:
    """
    Full strategy pipeline for one symbol.
    1. Open-position check
    2. Regime classification
    3. Persistence gate (actionable regimes only)
    4. Trend module, then reversal module
    5. Final confidence gate
    6. Cooldown check
    """
    if _has_open_position(features.symbol):
        logger.debug(f"{features.symbol}: skipping – open position already exists")
        return None

    regime_result = classify_regime(features)
    logger.debug(f"{features.symbol}: regime={regime_result.regime.value}")

    # Persistence gate: only fire if this regime has held for REGIME_PERSIST_TICKS
    # consecutive ticks. Prevents signals on transient 1-2 tick regime flips.
    if regime_result.regime.value in ACTIONABLE_REGIMES:
        if not _regime_persists(features.symbol, regime_result.regime.value):
            logger.debug(
                f"{features.symbol}: regime {regime_result.regime.value!r} "
                f"not yet persisted for {REGIME_PERSIST_TICKS} ticks"
            )
            return None

    signal = score_trend(features, regime_result)
    if signal is None:
        signal = score_reversal(features, regime_result)

    if signal is None:
        return None

    if signal.confidence < MIN_EMIT_CONFIDENCE:
        logger.debug(f"{features.symbol}: final confidence {signal.confidence:.0f} below {MIN_EMIT_CONFIDENCE}")
        return None

    cooldown_key = (
        signal.symbol.upper(),
        signal.direction,
        signal.strategy_type,
    )
    if _in_cooldown(cooldown_key):
        logger.debug(f"{features.symbol}: in cooldown for {signal.direction}/{signal.strategy_type}")
        return None

    _mark_cooldown(cooldown_key)
    logger.info(
        f"Signal: {signal.symbol} {signal.direction} conf={signal.confidence:.0f} "
        f"[{signal.strategy_type}/{signal.regime}]"
    )
    return signal
```

- [ ] **Step 4: Run integration tests to verify they pass**

```bash
pytest tests/test_regime_persistence.py -v
```

Expected: All 11 PASSED.

- [ ] **Step 5: Commit**

```bash
git add app/strategy/engine.py tests/test_regime_persistence.py
git commit -m "feat: add regime persistence gate to run_strategy()"
```

---

## Task 3: Fix existing tests broken by the gate

The gate causes `run_strategy()` to return `None` for any test that doesn't have 3 matching `market_features` rows pre-seeded. This task updates `test_engine.py` and `test_signal_outcomes.py`.

**Files:**
- Modify: `tests/test_engine.py`
- Modify: `tests/test_signal_outcomes.py`

- [ ] **Step 1: Run the full test suite to see what breaks**

```bash
pytest tests/test_engine.py tests/test_signal_outcomes.py -v 2>&1 | grep -E "PASSED|FAILED|ERROR"
```

Expected: Several FAILED in both files (tests that assert `signal is not None`).

- [ ] **Step 2: Import `_seed_features` from `conftest` in `test_engine.py`**

At the top of `tests/test_engine.py`, add:

```python
from conftest import _seed_features
```

pytest adds `tests/` to `sys.path`, so `from conftest import _seed_features` works without a package qualifier.

- [ ] **Step 3: Update tests in `test_engine.py` that expect a signal**

Replace each of the following tests with the seeded version. (Tests that assert `None` — `test_run_strategy_returns_none_for_flat_market`, `test_degraded_mode_no_signal_when_4h_oi_too_low` — need no changes.)

**`test_run_strategy_returns_signal_for_strong_bull`:**
```python
def test_run_strategy_returns_signal_for_strong_bull():
    reset_cooldown()
    from app.db.database import get_db
    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull")
    signal = eng.run_strategy(bull_features())
    assert signal is not None
    assert signal.direction == "long"
    assert signal.strategy_type == "trend"
```

**`test_no_signal_when_simulated_order_exists`:**
```python
def test_no_signal_when_simulated_order_exists():
    """No alert should fire if a dry-run order is already open for the symbol."""
    reset_cooldown()
    from app.db.database import get_db
    with get_db() as conn:
        conn.execute(
            "INSERT INTO orders (symbol, side, size, mode, status) VALUES (?, ?, ?, ?, ?)",
            ("BTC", "buy", 1.0, "dry_run", "simulated"),
        )
        # BTC hits _has_open_position() before the gate — no seeding needed for BTC.
        # ETH must reach the gate and pass it.
        _seed_features(conn, "ETH", "trending_bull")
    assert eng.run_strategy(bull_features("BTC")) is None
    # Other symbols must still fire
    assert eng.run_strategy(bull_features("ETH")) is not None
```

**`test_cooldown_suppresses_repeat`:**
```python
def test_cooldown_suppresses_repeat():
    reset_cooldown()
    from app.db.database import get_db
    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull")
    r1 = eng.run_strategy(bull_features())
    assert r1 is not None
    # No re-seeding: same 3 rows are still in DB, gate still passes.
    # r2 is blocked by cooldown, not the gate.
    r2 = eng.run_strategy(bull_features())
    assert r2 is None
```

**`test_cooldown_is_per_symbol`:**
```python
def test_cooldown_is_per_symbol():
    reset_cooldown()
    from app.db.database import get_db
    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull")
        _seed_features(conn, "ETH", "trending_bull")
    r_btc = eng.run_strategy(bull_features("BTC"))
    assert r_btc is not None
    r_eth = eng.run_strategy(bull_features("ETH"))
    assert r_eth is not None
```

**`test_cooldown_allows_opposite_direction_same_symbol`:**
```python
def test_cooldown_allows_opposite_direction_same_symbol():
    reset_cooldown()
    from app.db.database import get_db

    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull")
    long_signal = eng.run_strategy(bull_features("BTC"))
    assert long_signal is not None

    # Re-seed BTC with trending_bear rows. _seed_features uses datetime.now()
    # so these rows are newer than the trending_bull rows — gate passes for bear.
    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bear")
    short_signal = eng.run_strategy(bear_features("BTC"))
    assert short_signal is not None
    assert short_signal.direction == "short"
```

**`test_degraded_mode_fires_with_4h_oi_and_funding_only`:**
```python
def test_degraded_mode_fires_with_4h_oi_and_funding_only():
    """Simulate what we actually get from CoinGlass: funding + 4h OI, nothing else."""
    reset_cooldown()
    from app.db.database import get_db
    with get_db() as conn:
        _seed_features(conn, "ETH", "trending_bull")
    features = MarketFeatures(
        symbol="ETH",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=None,
        oi_change_4h_pct=6.0,
        taker_buy_ratio_1h=None,
        taker_buy_ratio_4h=0.60,
        funding_rate=0.0035,
    )
    signal = eng.run_strategy(features)
    assert signal is not None
    assert signal.direction == "long"
    assert signal.strategy_type == "trend"
    assert "4h" in signal.reasoning
```

**`test_save_and_retrieve_signal`:**
```python
def test_save_and_retrieve_signal(tmp_path, monkeypatch):
    from app.db.database import init_db, get_db
    from app.config import settings
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()
    reset_cooldown()

    # Seed inside the patched DB (monkeypatch redirects get_db() to tmp_path)
    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull")

    signal = eng.run_strategy(bull_features())
    assert signal is not None
    sig_id = eng.save_signal(signal)
    assert sig_id > 0

    rows = eng.get_recent_signals(10)
    assert len(rows) == 1
    assert rows[0]["strategy_type"] == "trend"
    assert rows[0]["regime"] == "trending_bull"
```

- [ ] **Step 4: Run `test_engine.py` to verify all tests pass**

```bash
pytest tests/test_engine.py -v
```

Expected: All PASSED.

- [ ] **Step 5: Update the two affected tests in `test_signal_outcomes.py`**

First add the import at the top of `tests/test_signal_outcomes.py`:

```python
from conftest import _seed_features
```

Both affected tests use `tmp_path` + `monkeypatch`. Seed inside the patched DB context, after `init_db()`.

**`test_save_signal_persists_price_at_signal`** — add 3 lines after `init_db()`:

```python
def test_save_signal_persists_price_at_signal(tmp_path, monkeypatch):
    """save_signal(signal, price=105.0) stores price_at_signal in the DB."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import run_strategy, save_signal
    from app.db.models import MarketFeatures
    from datetime import datetime, timezone
    from app.strategy import engine as eng

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()
    eng._last_signal_time.clear()

    # Seed rows into the patched DB so the persistence gate passes.
    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull")

    features = MarketFeatures(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=4.0,
        taker_buy_ratio_1h=0.65,
        funding_rate=0.0002,
    )
    signal = run_strategy(features)
    assert signal is not None

    sig_id = save_signal(signal, price=105.0)

    with get_db() as conn:
        row = conn.execute(
            "SELECT price_at_signal FROM signals WHERE id = ?", (sig_id,)
        ).fetchone()
    assert row["price_at_signal"] == 105.0
```

**`test_save_signal_price_defaults_to_none`** — same seeding block:

```python
def test_save_signal_price_defaults_to_none(tmp_path, monkeypatch):
    """save_signal(signal) without price stores NULL price_at_signal."""
    from app.db.database import init_db, get_db
    from app.config import settings
    from app.strategy.engine import run_strategy, save_signal
    from app.db.models import MarketFeatures
    from datetime import datetime, timezone
    from app.strategy import engine as eng

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    init_db()
    eng._last_signal_time.clear()

    # Seed rows into the patched DB so the persistence gate passes.
    with get_db() as conn:
        _seed_features(conn, "BTC", "trending_bull")

    features = MarketFeatures(
        symbol="BTC",
        timestamp=datetime.now(timezone.utc),
        oi_change_1h_pct=4.0,
        taker_buy_ratio_1h=0.65,
        funding_rate=0.0002,
    )
    signal = run_strategy(features)
    assert signal is not None

    sig_id = save_signal(signal)  # no price

    with get_db() as conn:
        row = conn.execute(
            "SELECT price_at_signal FROM signals WHERE id = ?", (sig_id,)
        ).fetchone()
    assert row["price_at_signal"] is None
```

- [ ] **Step 6: Run `test_signal_outcomes.py` to verify all tests pass**

```bash
pytest tests/test_signal_outcomes.py -v
```

Expected: All PASSED.

- [ ] **Step 7: Run the full test suite**

```bash
pytest --tb=short 2>&1 | tail -20
```

Expected: All tests PASSED with no failures.

- [ ] **Step 8: Commit**

```bash
git add tests/test_engine.py tests/test_signal_outcomes.py
git commit -m "test: update fixtures for regime persistence gate"
```

---

## NOT in scope

- Dynamic `REGIME_PERSIST_TICKS` tuning — constant is sufficient until outcome data informs whether 3 is right
- Per-regime tick thresholds (e.g., SQUEEZE_FLUSH requiring fewer ticks) — deferred; gate applies uniformly
- Timestamp recency check on DB rows — accepted risk; `classify_regime()` always runs on fresh live data first
- Changes to regime classification logic — gate lives in engine.py, not regime.py

## What already exists

| Existing code | Used by this plan |
|---|---|
| `_has_open_position()` in `engine.py` | Pattern for opening own DB connection — `_regime_persists()` follows the same pattern |
| `market_features` table + `(symbol, captured_at)` index | `_regime_persists()` queries this table — no schema changes needed |
| `get_db()` context manager | Used by `_regime_persists()` and `_seed_features` in tests |
| `SIGNAL_COOLDOWN_HOURS`, `MIN_EMIT_CONFIDENCE` constants | `REGIME_PERSIST_TICKS` and `ACTIONABLE_REGIMES` follow the same module-level constant pattern |

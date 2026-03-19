# Signal Outcome Tracking Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Track whether trading signals predicted the correct price direction at 1h/4h/24h horizons, and display win-rate analytics and per-signal detail pages in the web UI.

**Architecture:** Add a `signal_outcomes` table + `price_at_signal` column to capture outcomes passively in the existing `market_data_loop`. Two new read-only routes expose aggregated win-rate stats and per-signal detail. All outcome checking is synchronous and DB-only — no new background loop.

**Tech Stack:** Python 3.11, FastAPI, SQLite (via `app/db/database.py`), Jinja2 templates. Tests use pytest with the existing `temp_db` autouse fixture.

**Spec:** `docs/superpowers/specs/2026-03-19-signal-outcome-tracking-design.md`

---

## File Map

| File | Action | Responsibility |
|---|---|---|
| `app/db/database.py` | Modify | Add FK pragma, migrations, `get_win_rate_stats()`, `get_signal_detail()`, constants |
| `app/db/models.py` | Modify | Add `SignalOutcome` dataclass |
| `app/strategy/engine.py` | Modify | Add `price` param to `save_signal()` |
| `app/services/orchestrator.py` | Modify | Add `_check_signal_outcomes()`, wire into loop, pass price to `save_signal()` |
| `app/api/routes.py` | Modify | Add `GET /signals/analytics` and `GET /signals/<id>` |
| `app/templates/signals_analytics.html` | Create | Win-rate table with client-side sort |
| `app/templates/signal_detail.html` | Create | Signal metadata + market context + outcome timeline |
| `app/templates/signals.html` | Modify | Link symbol cell to `/signals/<id>` |
| `tests/test_signal_outcomes.py` | Create | All new tests for this feature |

---

## Task 1: DB Migrations — `price_at_signal` column + `signal_outcomes` table + FK pragma

**Files:**
- Modify: `app/db/database.py`
- Test: `tests/test_signal_outcomes.py` (create)

- [ ] **Step 1: Write the failing tests**

Create `tests/test_signal_outcomes.py`:

```python
"""Tests for signal outcome tracking — DB layer."""
import sqlite3
import pytest
from app.db.database import get_db, init_db


def test_price_at_signal_column_exists():
    """signals table must have price_at_signal column after init_db."""
    with get_db() as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(signals)").fetchall()}
    assert "price_at_signal" in cols


def test_signal_outcomes_table_exists():
    """signal_outcomes table must exist after init_db."""
    with get_db() as conn:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
    assert "signal_outcomes" in tables


def test_signal_outcomes_horizon_check_constraint():
    """signal_outcomes.horizon must only accept '1h', '4h', '24h'."""
    with get_db() as conn:
        # Insert a valid signal first
        conn.execute(
            "INSERT INTO signals (symbol, direction, confidence, reasoning, status) "
            "VALUES ('BTC', 'long', 60.0, 'test', 'executed')"
        )
        sig_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # Valid horizon should succeed
        conn.execute(
            "INSERT INTO signal_outcomes (signal_id, horizon, price_at_check, pct_move, direction_correct) "
            "VALUES (?, '1h', 100.0, 0.01, 1)", (sig_id,)
        )

        # Invalid horizon should fail
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO signal_outcomes (signal_id, horizon, price_at_check, pct_move, direction_correct) "
                "VALUES (?, 'bad', 100.0, 0.01, 1)", (sig_id,)
            )


def test_signal_outcomes_unique_per_horizon():
    """Inserting duplicate (signal_id, horizon) must be ignored with INSERT OR IGNORE."""
    with get_db() as conn:
        conn.execute(
            "INSERT INTO signals (symbol, direction, confidence, reasoning, status) "
            "VALUES ('BTC', 'long', 60.0, 'test', 'executed')"
        )
        sig_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO signal_outcomes (signal_id, horizon, price_at_check, pct_move, direction_correct) "
            "VALUES (?, '1h', 100.0, 0.01, 1)", (sig_id,)
        )
        # INSERT OR IGNORE should not raise
        conn.execute(
            "INSERT OR IGNORE INTO signal_outcomes (signal_id, horizon, price_at_check, pct_move, direction_correct) "
            "VALUES (?, '1h', 110.0, 0.10, 1)", (sig_id,)
        )
        count = conn.execute(
            "SELECT COUNT(*) FROM signal_outcomes WHERE signal_id = ? AND horizon = '1h'",
            (sig_id,)
        ).fetchone()[0]
    assert count == 1  # second insert was ignored


def test_foreign_key_enforcement():
    """signal_outcomes must not allow orphan signal_id when FK pragma is on."""
    with get_db() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO signal_outcomes (signal_id, horizon, price_at_check, pct_move, direction_correct) "
                "VALUES (99999, '1h', 100.0, 0.01, 1)"
            )
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
cd /Users/jeremy/dev/trading-ralph-hl
pytest tests/test_signal_outcomes.py -v
```

Expected: 5 FAILs (columns/table don't exist yet, FK not enforced)

- [ ] **Step 3: Add `PRAGMA foreign_keys = ON` to `get_db()`**

In `app/db/database.py`, modify `get_db()`:

```python
@contextmanager
def get_db() -> Generator[sqlite3.Connection, None, None]:
    """Context manager providing a committed-or-rolled-back DB connection."""
    conn = sqlite3.connect(settings.database_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
```

- [ ] **Step 4: Add `_migrate_signal_outcomes_table()` and wire it into `init_db()`**

Add this function to `app/db/database.py` after `_migrate_market_features_table`:

```python
def _migrate_signal_outcomes_table(conn) -> None:
    """Create signal_outcomes table and add price_at_signal to signals if not exists."""
    # Add price_at_signal to signals
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(signals)").fetchall()}
    if "price_at_signal" not in existing_cols:
        conn.execute("ALTER TABLE signals ADD COLUMN price_at_signal REAL")

    # Create signal_outcomes table
    conn.execute("""
        CREATE TABLE IF NOT EXISTS signal_outcomes (
            id                INTEGER PRIMARY KEY,
            signal_id         INTEGER NOT NULL REFERENCES signals(id) ON DELETE CASCADE,
            horizon           TEXT NOT NULL CHECK (horizon IN ('1h', '4h', '24h')),
            price_at_check    REAL,
            pct_move          REAL,
            direction_correct INTEGER CHECK (direction_correct IN (0, 1)),
            checked_at        TIMESTAMP DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            UNIQUE(signal_id, horizon)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_signal_outcomes_signal_id "
        "ON signal_outcomes(signal_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_signals_symbol_created "
        "ON signals(symbol, created_at)"
    )
```

In `init_db()`, add the call alongside the other migrations:

```python
def init_db() -> None:
    """Create all tables if they do not exist."""
    with get_db() as conn:
        conn.executescript("""...""")  # existing tables unchanged
        _migrate_signals_table(conn)
        _migrate_orders_table(conn)
        _migrate_market_features_table(conn)
        _migrate_signal_outcomes_table(conn)   # ← add this line
    logger.info("Database initialized")
```

- [ ] **Step 5: Run tests to verify they pass**

```bash
pytest tests/test_signal_outcomes.py -v
```

Expected: 5 PASSes

- [ ] **Step 6: Commit**

```bash
git add app/db/database.py tests/test_signal_outcomes.py
git commit -m "feat: add signal_outcomes table, price_at_signal column, FK pragma"
```

---

## Task 2: `SignalOutcome` Model

**Files:**
- Modify: `app/db/models.py`
- Test: `tests/test_signal_outcomes.py`

- [ ] **Step 1: Write the failing test**

Append to `tests/test_signal_outcomes.py`:

```python
def test_signal_outcome_model():
    """SignalOutcome model instantiates correctly."""
    from app.db.models import SignalOutcome
    outcome = SignalOutcome(
        signal_id=1,
        horizon="1h",
        price_at_check=105.0,
        pct_move=0.05,
        direction_correct=1,
    )
    assert outcome.signal_id == 1
    assert outcome.horizon == "1h"
    assert outcome.pct_move == 0.05
```

- [ ] **Step 2: Run to verify it fails**

```bash
pytest tests/test_signal_outcomes.py::test_signal_outcome_model -v
```

Expected: FAIL — `ImportError: cannot import name 'SignalOutcome'`

- [ ] **Step 3: Add `SignalOutcome` to `app/db/models.py`**

Append to `app/db/models.py`:

```python
class SignalOutcome(BaseModel):
    id: Optional[int] = None
    signal_id: int
    horizon: str
    price_at_check: Optional[float] = None
    pct_move: Optional[float] = None
    direction_correct: Optional[int] = None
    checked_at: Optional[datetime] = None
```

- [ ] **Step 4: Run to verify it passes**

```bash
pytest tests/test_signal_outcomes.py::test_signal_outcome_model -v
```

- [ ] **Step 5: Commit**

```bash
git add app/db/models.py tests/test_signal_outcomes.py
git commit -m "feat: add SignalOutcome model"
```

---

## Task 3: `save_signal()` Accepts Price

**Files:**
- Modify: `app/strategy/engine.py`
- Test: `tests/test_signal_outcomes.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_signal_outcomes.py`:

```python
def test_save_signal_stores_price_at_signal():
    """save_signal(signal, price=X) persists price_at_signal."""
    from app.db.models import Signal
    from app.strategy.engine import save_signal
    from app.db.database import get_db

    sig = Signal(symbol="BTC", direction="long", confidence=65.0, reasoning="test",
                 strategy_type="trend", regime="trending_bull")
    sig_id = save_signal(sig, price=42000.0)

    with get_db() as conn:
        row = conn.execute("SELECT price_at_signal FROM signals WHERE id = ?", (sig_id,)).fetchone()
    assert row["price_at_signal"] == 42000.0


def test_save_signal_stores_null_when_no_price():
    """save_signal(signal) without price leaves price_at_signal NULL."""
    from app.db.models import Signal
    from app.strategy.engine import save_signal
    from app.db.database import get_db

    sig = Signal(symbol="ETH", direction="short", confidence=55.0, reasoning="test",
                 strategy_type="reversal", regime="squeeze_flush")
    sig_id = save_signal(sig)

    with get_db() as conn:
        row = conn.execute("SELECT price_at_signal FROM signals WHERE id = ?", (sig_id,)).fetchone()
    assert row["price_at_signal"] is None
```

- [ ] **Step 2: Run to verify they fail**

```bash
pytest tests/test_signal_outcomes.py::test_save_signal_stores_price_at_signal tests/test_signal_outcomes.py::test_save_signal_stores_null_when_no_price -v
```

Expected: FAILs — `save_signal()` does not yet accept a `price` argument

- [ ] **Step 3: Update `save_signal()` in `app/strategy/engine.py`**

Replace the existing `save_signal` function:

```python
def save_signal(signal: Signal, price: Optional[float] = None) -> int:
    """Persist a signal and return its row id. Pass price to enable outcome tracking."""
    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO signals
                (symbol, direction, confidence, reasoning,
                 strategy_type, regime,
                 invalidation_price, take_profit_idea, suggested_size,
                 status, price_at_signal)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                signal.symbol, signal.direction, signal.confidence, signal.reasoning,
                signal.strategy_type, signal.regime,
                signal.invalidation_price, signal.take_profit_idea,
                signal.suggested_size, signal.status,
                price,
            ),
        )
        signal_id = cursor.lastrowid

    log_event(
        "signal_created",
        f"Signal: {signal.symbol} {signal.direction} conf={signal.confidence:.0f} [{signal.strategy_type}/{signal.regime}]",
    )
    return signal_id
```

Also add `Optional` to the imports at the top of `app/strategy/engine.py` if not already present (it is — `from typing import Dict, List, Optional`).

- [ ] **Step 4: Update the call site in `app/services/orchestrator.py`**

In `market_data_loop()`, change:

```python
# Before:
if signal:
    signal_id = save_signal(signal)
    signal.id = signal_id
    await send_signal_alert(signal)

# After:
if signal:
    signal_id = save_signal(signal, price=market_data.price)
    signal.id = signal_id
    await send_signal_alert(signal)
```

- [ ] **Step 5: Run to verify tests pass**

```bash
pytest tests/test_signal_outcomes.py::test_save_signal_stores_price_at_signal tests/test_signal_outcomes.py::test_save_signal_stores_null_when_no_price -v
```

- [ ] **Step 6: Run full test suite to confirm no regressions**

```bash
pytest -v
```

Expected: all green

- [ ] **Step 7: Commit**

```bash
git add app/strategy/engine.py app/services/orchestrator.py tests/test_signal_outcomes.py
git commit -m "feat: save_signal accepts price, passes price_at_signal to DB"
```

---

## Task 4: `_check_signal_outcomes()` in Orchestrator

**Files:**
- Modify: `app/services/orchestrator.py`
- Test: `tests/test_signal_outcomes.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_signal_outcomes.py`:

```python
def _insert_signal(conn, symbol="BTC", direction="long", status="executed",
                   price_at_signal=100.0, hours_ago=2.0):
    """Helper: insert a signal with a backdated created_at.

    Use SQLite's datetime format "YYYY-MM-DD HH:MM:SS" (no T, no timezone) to
    match the format that DEFAULT CURRENT_TIMESTAMP produces in production.
    The outcome-check query uses string comparison, so format must be consistent.
    """
    from datetime import datetime, timedelta, timezone
    created = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "INSERT INTO signals (symbol, direction, confidence, reasoning, strategy_type, "
        "regime, status, price_at_signal, created_at) VALUES (?, ?, 60.0, 'test', "
        "'trend', 'trending_bull', ?, ?, ?)",
        (symbol, direction, status, price_at_signal, created)
    )
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_check_signal_outcomes_records_1h_after_elapsed():
    """1h outcome is recorded after 2 hours have passed."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        sig_id = _insert_signal(conn, hours_ago=2.0, price_at_signal=100.0)

    _check_signal_outcomes("BTC", current_price=105.0)

    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM signal_outcomes WHERE signal_id = ? AND horizon = '1h'",
            (sig_id,)
        ).fetchone()

    assert row is not None
    assert abs(row["pct_move"] - 0.05) < 0.0001
    assert row["direction_correct"] == 1  # long, price went up


def test_check_signal_outcomes_correct_for_short():
    """Short signal with price decrease is direction_correct=1."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        sig_id = _insert_signal(conn, direction="short", hours_ago=2.0, price_at_signal=100.0)

    _check_signal_outcomes("BTC", current_price=95.0)

    with get_db() as conn:
        row = conn.execute(
            "SELECT direction_correct FROM signal_outcomes WHERE signal_id = ? AND horizon = '1h'",
            (sig_id,)
        ).fetchone()

    assert row["direction_correct"] == 1  # short, price went down ✓


def test_check_signal_outcomes_wrong_direction():
    """Long signal with price decrease is direction_correct=0."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        sig_id = _insert_signal(conn, direction="long", hours_ago=2.0, price_at_signal=100.0)

    _check_signal_outcomes("BTC", current_price=95.0)

    with get_db() as conn:
        row = conn.execute(
            "SELECT direction_correct FROM signal_outcomes WHERE signal_id = ? AND horizon = '1h'",
            (sig_id,)
        ).fetchone()

    assert row["direction_correct"] == 0


def test_check_signal_outcomes_no_duplicate_on_repeat_call():
    """Calling _check_signal_outcomes twice does not create duplicate rows."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        _insert_signal(conn, hours_ago=2.0)

    _check_signal_outcomes("BTC", current_price=105.0)
    _check_signal_outcomes("BTC", current_price=106.0)  # second call

    with get_db() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM signal_outcomes WHERE horizon = '1h'"
        ).fetchone()[0]
    assert count == 1


def test_check_signal_outcomes_skips_null_price_at_signal():
    """Signals with NULL price_at_signal are never checked."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        _insert_signal(conn, hours_ago=2.0, price_at_signal=None)

    _check_signal_outcomes("BTC", current_price=105.0)

    with get_db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM signal_outcomes").fetchone()[0]
    assert count == 0


def test_check_signal_outcomes_skips_non_acted_on_signals():
    """Rejected/blocked/new signals are not checked."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        for status in ("new", "rejected", "blocked", "failed"):
            _insert_signal(conn, hours_ago=2.0, status=status)

    _check_signal_outcomes("BTC", current_price=105.0)

    with get_db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM signal_outcomes").fetchone()[0]
    assert count == 0


def test_check_signal_outcomes_only_past_horizon():
    """A signal created 30 minutes ago does not get a 1h outcome yet."""
    from app.services.orchestrator import _check_signal_outcomes
    from app.db.database import get_db

    with get_db() as conn:
        _insert_signal(conn, hours_ago=0.5, price_at_signal=100.0)

    _check_signal_outcomes("BTC", current_price=105.0)

    with get_db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM signal_outcomes").fetchone()[0]
    assert count == 0
```

- [ ] **Step 2: Run to verify they fail**

```bash
pytest tests/test_signal_outcomes.py -k "check_signal_outcomes" -v
```

Expected: 7 FAILs — `_check_signal_outcomes` does not exist yet

- [ ] **Step 3: Add `_check_signal_outcomes()` to `app/services/orchestrator.py`**

Add after `_update_dry_run_pnl`:

```python
def _check_signal_outcomes(symbol: str, current_price: float) -> None:
    """
    For each horizon (1h, 4h, 24h), find acted-on signals for this symbol
    that have passed the horizon boundary and have no outcome row yet.
    Records direction_correct and pct_move.
    """
    from datetime import datetime, timedelta, timezone
    HORIZON_DELTAS = {
        "1h":  timedelta(hours=1),
        "4h":  timedelta(hours=4),
        "24h": timedelta(hours=24),
    }
    now = datetime.now(timezone.utc)

    with get_db() as conn:
        for horizon, delta in HORIZON_DELTAS.items():
            # Use the same format as SQLite's DEFAULT CURRENT_TIMESTAMP ("YYYY-MM-DD HH:MM:SS")
            # so string comparison in the query is consistent with production rows.
            cutoff = (now - delta).strftime("%Y-%m-%d %H:%M:%S")
            rows = conn.execute(
                """
                SELECT id, direction, price_at_signal
                FROM signals
                WHERE symbol = ?
                  AND status IN ('executed', 'approved')
                  AND price_at_signal IS NOT NULL
                  AND created_at <= ?
                  AND NOT EXISTS (
                      SELECT 1 FROM signal_outcomes
                      WHERE signal_id = signals.id AND horizon = ?
                  )
                """,
                (symbol, cutoff, horizon),
            ).fetchall()

            for row in rows:
                pct_move = (current_price - row["price_at_signal"]) / row["price_at_signal"]
                correct = (
                    1 if (row["direction"] == "long" and pct_move > 0)
                    or (row["direction"] == "short" and pct_move < 0)
                    else 0
                )
                conn.execute(
                    "INSERT OR IGNORE INTO signal_outcomes "
                    "(signal_id, horizon, price_at_check, pct_move, direction_correct) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (row["id"], horizon, current_price, pct_move, correct),
                )
```

- [ ] **Step 4: Wire `_check_signal_outcomes` into `market_data_loop()`**

In `market_data_loop()`, add the call alongside `_update_dry_run_pnl`:

```python
if market_data.price:
    _update_dry_run_pnl(symbol, market_data.price)
    _check_signal_outcomes(symbol, market_data.price)  # ← add this line
```

- [ ] **Step 5: Run tests to verify they pass**

```bash
pytest tests/test_signal_outcomes.py -k "check_signal_outcomes" -v
```

- [ ] **Step 6: Run full suite**

```bash
pytest -v
```

- [ ] **Step 7: Commit**

```bash
git add app/services/orchestrator.py tests/test_signal_outcomes.py
git commit -m "feat: add _check_signal_outcomes, wire into market_data_loop"
```

---

## Task 5: DB Query Helpers — `get_win_rate_stats()` and `get_signal_detail()`

**Files:**
- Modify: `app/db/database.py`
- Test: `tests/test_signal_outcomes.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_signal_outcomes.py`:

```python
def _seed_outcome(conn, symbol="BTC", direction="long", strategy="trend",
                  regime="trending_bull", confidence=75.0, horizon="1h",
                  direction_correct=1):
    """Insert a signal + outcome row for analytics tests.

    Use SQLite's datetime format "YYYY-MM-DD HH:MM:SS" so the stored
    created_at is consistent with DEFAULT CURRENT_TIMESTAMP production rows.
    This matters for get_signal_detail's market context join which uses
    datetime(signal["created_at"], ...) as an argument.
    """
    from datetime import datetime, timedelta, timezone
    created = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "INSERT INTO signals (symbol, direction, confidence, reasoning, strategy_type, "
        "regime, status, price_at_signal, created_at) VALUES (?, ?, ?, 'test', ?, ?, "
        "'executed', 100.0, ?)",
        (symbol, direction, confidence, strategy, regime, created)
    )
    sig_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        "INSERT INTO signal_outcomes (signal_id, horizon, price_at_check, pct_move, direction_correct) "
        "VALUES (?, ?, 105.0, 0.05, ?)",
        (sig_id, horizon, direction_correct)
    )
    return sig_id


def test_get_win_rate_stats_basic():
    """Returns a row with correct win rate for a group with 3+ outcomes."""
    from app.db.database import get_db, get_win_rate_stats

    with get_db() as conn:
        for _ in range(3):
            _seed_outcome(conn, direction_correct=1)

    stats = get_win_rate_stats()
    assert len(stats) == 1
    row = stats[0]
    assert row["strategy_type"] == "trend"
    assert row["direction"] == "long"
    assert row["1h_win_pct"] == 100.0
    assert row["1h_n"] == 3


def test_get_win_rate_stats_below_min_sample():
    """Rows with fewer than 3 outcomes report win_pct=None."""
    from app.db.database import get_db, get_win_rate_stats

    with get_db() as conn:
        _seed_outcome(conn, direction_correct=1)
        _seed_outcome(conn, direction_correct=0)

    stats = get_win_rate_stats()
    assert stats[0]["1h_win_pct"] is None
    assert stats[0]["1h_n"] == 2


def test_get_win_rate_stats_mixed_win_rate():
    """2 wins out of 4 = 50%."""
    from app.db.database import get_db, get_win_rate_stats

    with get_db() as conn:
        for correct in [1, 1, 0, 0]:
            _seed_outcome(conn, direction_correct=correct)

    stats = get_win_rate_stats()
    assert stats[0]["1h_win_pct"] == 50.0


def test_get_signal_detail_returns_signal():
    """get_signal_detail returns signal metadata for a valid ID."""
    from app.db.database import get_db, get_signal_detail

    with get_db() as conn:
        conn.execute(
            "INSERT INTO signals (symbol, direction, confidence, reasoning, status) "
            "VALUES ('ETH', 'short', 70.0, 'reason', 'executed')"
        )
        sig_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

    detail = get_signal_detail(sig_id, staleness_window_secs=120)
    assert detail is not None
    assert detail["symbol"] == "ETH"
    assert detail["direction"] == "short"


def test_get_signal_detail_returns_none_for_missing_id():
    """get_signal_detail returns None for an unknown signal ID."""
    from app.db.database import get_signal_detail

    result = get_signal_detail(99999, staleness_window_secs=120)
    assert result is None


def test_get_signal_detail_includes_outcomes():
    """get_signal_detail includes outcome rows keyed by horizon."""
    from app.db.database import get_db, get_signal_detail

    with get_db() as conn:
        sig_id = _seed_outcome(conn, horizon="1h", direction_correct=1)

    detail = get_signal_detail(sig_id, staleness_window_secs=120)
    assert "1h" in detail["outcomes"]
    assert detail["outcomes"]["1h"]["direction_correct"] == 1


def test_get_signal_detail_market_context_populated():
    """get_signal_detail populates market_context when a matching market_features row exists."""
    from datetime import datetime, timedelta, timezone
    from app.db.database import get_db, get_signal_detail

    created = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        conn.execute(
            "INSERT INTO signals (symbol, direction, confidence, reasoning, status, created_at) "
            "VALUES ('BTC', 'long', 60.0, 'test', 'executed', ?)",
            (created,)
        )
        sig_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        # Insert a market_features row with the same symbol and timestamp
        conn.execute(
            "INSERT INTO market_features (symbol, funding_rate, oi_usd, oi_change_1h_pct, "
            "oi_change_4h_pct, taker_buy_ratio_1h, taker_buy_ratio_4h, "
            "long_liq_1h_usd, short_liq_1h_usd, regime, captured_at) "
            "VALUES ('BTC', 0.0001, 1000000, 2.5, 5.0, 0.6, 0.55, 50000, 30000, 'trending_bull', ?)",
            (created,)
        )

    detail = get_signal_detail(sig_id, staleness_window_secs=120)
    assert detail["market_context"] is not None
    assert detail["market_context"]["regime"] == "trending_bull"
```

- [ ] **Step 2: Run to verify they fail**

```bash
pytest tests/test_signal_outcomes.py -k "win_rate or signal_detail" -v
```

Expected: FAILs — functions don't exist yet

- [ ] **Step 3: Add constants and helpers to `app/db/database.py`**

Add after the existing helpers (`get_pnl_summary`):

```python
WIN_RATE_MIN_SAMPLE = 3


def _conf_band(conf) -> str:
    if conf is None:
        return "unknown"
    if conf >= 70:
        return "70+"
    if conf >= 50:
        return "50-69"
    return "0-49"


def get_win_rate_stats() -> list:
    """
    Return win-rate analytics grouped by (strategy_type, regime, direction, conf_band).
    Each row has signal_count and per-horizon win_pct/n fields.
    win_pct is None when sample count < WIN_RATE_MIN_SAMPLE.
    """
    from collections import defaultdict

    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT s.id, s.strategy_type, s.regime, s.direction, s.confidence,
                   so.horizon, so.direction_correct
            FROM signals s
            JOIN signal_outcomes so ON so.signal_id = s.id
            WHERE s.status IN ('executed', 'approved')
              AND so.direction_correct IS NOT NULL
            """
        ).fetchall()

    groups: dict = defaultdict(lambda: {"signals": set(), "1h": [], "4h": [], "24h": []})
    for row in rows:
        band = _conf_band(row["confidence"])
        regime = row["regime"] or "unknown"
        key = (row["strategy_type"] or "unknown", regime, row["direction"], band)
        groups[key]["signals"].add(row["id"])
        groups[key][row["horizon"]].append(row["direction_correct"])

    result = []
    for (strategy, regime, direction, band), data in sorted(groups.items()):
        entry = {
            "strategy_type": strategy,
            "regime": regime,
            "direction": direction,
            "conf_band": band,
            "signal_count": len(data["signals"]),
        }
        for h in ("1h", "4h", "24h"):
            outcomes = data[h]
            n = len(outcomes)
            entry[f"{h}_n"] = n
            if n >= WIN_RATE_MIN_SAMPLE:
                entry[f"{h}_win_pct"] = round(100 * sum(outcomes) / n, 1)
            else:
                entry[f"{h}_win_pct"] = None
        result.append(entry)

    return result


def get_signal_detail(signal_id: int, staleness_window_secs: int) -> dict | None:
    """
    Return full signal detail: metadata, nearest market context, and outcome rows.
    Returns None if signal_id not found.
    """
    with get_db() as conn:
        signal_row = conn.execute(
            "SELECT * FROM signals WHERE id = ?", (signal_id,)
        ).fetchone()
        if not signal_row:
            return None

        signal = dict(signal_row)

        # Nearest market_features within staleness_window_secs of signal.created_at
        context_row = conn.execute(
            """
            SELECT * FROM market_features
            WHERE symbol = ?
              AND captured_at BETWEEN datetime(?, ?) AND datetime(?, ?)
            ORDER BY ABS(JULIANDAY(captured_at) - JULIANDAY(?))
            LIMIT 1
            """,
            (
                signal["symbol"],
                signal["created_at"], f"-{staleness_window_secs} seconds",
                signal["created_at"], f"+{staleness_window_secs} seconds",
                signal["created_at"],
            ),
        ).fetchone()
        signal["market_context"] = dict(context_row) if context_row else None

        # Outcome rows keyed by horizon
        outcome_rows = conn.execute(
            "SELECT * FROM signal_outcomes WHERE signal_id = ?", (signal_id,)
        ).fetchall()
        signal["outcomes"] = {row["horizon"]: dict(row) for row in outcome_rows}

    return signal
```

- [ ] **Step 4: Run tests to verify they pass**

```bash
pytest tests/test_signal_outcomes.py -k "win_rate or signal_detail" -v
```

- [ ] **Step 5: Run full suite**

```bash
pytest -v
```

- [ ] **Step 6: Commit**

```bash
git add app/db/database.py tests/test_signal_outcomes.py
git commit -m "feat: add get_win_rate_stats and get_signal_detail DB helpers"
```

---

## Task 6: Routes — `/signals/analytics` and `/signals/<id>`

**Files:**
- Modify: `app/api/routes.py`
- Test: `tests/test_signal_outcomes.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_signal_outcomes.py`:

```python
def test_analytics_route_returns_200():
    """GET /signals/analytics returns 200 (empty stats is fine)."""
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    response = client.get("/signals/analytics")
    assert response.status_code == 200


def test_signal_detail_route_returns_200():
    """GET /signals/<id> returns 200 for a valid signal."""
    from fastapi.testclient import TestClient
    from app.main import app
    from app.db.database import get_db

    with get_db() as conn:
        conn.execute(
            "INSERT INTO signals (symbol, direction, confidence, reasoning, status) "
            "VALUES ('BTC', 'long', 60.0, 'test', 'executed')"
        )
        sig_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

    client = TestClient(app)
    response = client.get(f"/signals/{sig_id}")
    assert response.status_code == 200


def test_signal_detail_route_returns_404():
    """GET /signals/<id> returns 404 for a nonexistent signal."""
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    response = client.get("/signals/99999")
    assert response.status_code == 404
```

- [ ] **Step 2: Run to verify they fail**

```bash
pytest tests/test_signal_outcomes.py -k "route" -v
```

Expected: FAILs — routes don't exist yet

- [ ] **Step 3: Add routes to `app/api/routes.py`**

Add these routes after the existing `/signals` page route (search for `async def signals_page`):

```python
@router.get("/signals/analytics", response_class=HTMLResponse)
async def signals_analytics(request: Request):
    from app.db.database import get_win_rate_stats
    ctx = _system_ctx()
    ctx.update(request=request, stats=get_win_rate_stats())
    return templates.TemplateResponse("signals_analytics.html", ctx)


@router.get("/signals/{signal_id}", response_class=HTMLResponse)
async def signal_detail(request: Request, signal_id: int):
    from app.db.database import get_signal_detail
    from fastapi import HTTPException
    detail = get_signal_detail(
        signal_id,
        staleness_window_secs=settings.coinglass_poll_interval * 2,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="Signal not found")
    ctx = _system_ctx()
    ctx.update(request=request, signal=detail)
    return templates.TemplateResponse("signal_detail.html", ctx)
```

**Important:** The `/signals/analytics` route must be declared **immediately before** `/signals/{signal_id}` in the file so FastAPI matches the literal path first. If the order is reversed, FastAPI tries to parse `"analytics"` as an integer `signal_id` and returns 422.

**Note on 404 behavior:** `raise HTTPException(status_code=404, detail="Signal not found")` returns JSON (`{"detail": "Signal not found"}`), not an HTML page. This is acceptable — it matches FastAPI's default error handling behavior and is consistent with the rest of the app's error responses.

- [ ] **Step 4: Create placeholder templates** (so routes don't 500 before templates exist)

Create `app/templates/signals_analytics.html`:

```html
{% extends "base.html" %}
{% block title %}Signal Analytics{% endblock %}
{% block content %}<h1>Signal Analytics</h1><p class="muted">Coming soon.</p>{% endblock %}
```

Create `app/templates/signal_detail.html`:

```html
{% extends "base.html" %}
{% block title %}Signal Detail{% endblock %}
{% block content %}<h1>Signal Detail</h1><p class="muted">Coming soon.</p>{% endblock %}
```

- [ ] **Step 5: Run tests to verify they pass**

```bash
pytest tests/test_signal_outcomes.py -k "route" -v
```

- [ ] **Step 6: Run full suite**

```bash
pytest -v
```

- [ ] **Step 7: Commit**

```bash
git add app/api/routes.py app/templates/signals_analytics.html app/templates/signal_detail.html tests/test_signal_outcomes.py
git commit -m "feat: add /signals/analytics and /signals/<id> routes"
```

---

## Task 7: Win Rate Analytics Template

**Files:**
- Modify: `app/templates/signals_analytics.html`

No automated tests — verify by running the server and visiting `/signals/analytics`.

- [ ] **Step 1: Replace placeholder with full template**

Replace `app/templates/signals_analytics.html`:

```html
{% extends "base.html" %}
{% block title %}Signal Analytics – Trading Assistant{% endblock %}

{% block content %}
<h1>Signal Analytics</h1>
<p class="muted">Win rates for acted-on signals (executed or approved). Horizons are approximate (±60s).</p>

{% if stats %}
<table id="analytics-table">
  <thead>
    <tr>
      <th onclick="sortTable(0)" style="cursor:pointer">Strategy ↕</th>
      <th onclick="sortTable(1)" style="cursor:pointer">Regime ↕</th>
      <th onclick="sortTable(2)" style="cursor:pointer">Dir ↕</th>
      <th onclick="sortTable(3)" style="cursor:pointer">Conf ↕</th>
      <th onclick="sortTable(4)" style="cursor:pointer">Signals ↕</th>
      <th onclick="sortTable(5)" style="cursor:pointer">1h Win% ↕</th>
      <th onclick="sortTable(6)" style="cursor:pointer">4h Win% ↕</th>
      <th onclick="sortTable(7)" style="cursor:pointer">24h Win% ↕</th>
    </tr>
  </thead>
  <tbody>
    {% for row in stats %}
    <tr>
      <td>{{ row.strategy_type }}</td>
      <td>{{ row.regime }}</td>
      <td class="{{ row.direction }}">{{ row.direction | upper }}</td>
      <td>{{ row.conf_band }}</td>
      <td>{{ row.signal_count }}</td>
      <td>{% if row['1h_win_pct'] is not none %}{{ row['1h_win_pct'] }}% <small class="muted">({{ row['1h_n'] }})</small>{% else %}<span class="muted">— ({{ row['1h_n'] }})</span>{% endif %}</td>
      <td>{% if row['4h_win_pct'] is not none %}{{ row['4h_win_pct'] }}% <small class="muted">({{ row['4h_n'] }})</small>{% else %}<span class="muted">— ({{ row['4h_n'] }})</span>{% endif %}</td>
      <td>{% if row['24h_win_pct'] is not none %}{{ row['24h_win_pct'] }}% <small class="muted">({{ row['24h_n'] }})</small>{% else %}<span class="muted">— ({{ row['24h_n'] }})</span>{% endif %}</td>
    </tr>
    {% endfor %}
  </tbody>
</table>
{% else %}
<p class="muted">No acted-on signals with outcomes yet. Outcomes are recorded automatically as horizons elapse.</p>
{% endif %}

<script>
(function() {
  function sortTable(col) {
    var table = document.getElementById('analytics-table');
    var tbody = table.querySelector('tbody');
    var rows = Array.from(tbody.querySelectorAll('tr'));
    var asc = table.dataset.sortCol == col && table.dataset.sortDir == 'asc';
    rows.sort(function(a, b) {
      var av = a.cells[col].textContent.trim();
      var bv = b.cells[col].textContent.trim();
      if (av.startsWith('—') || av === '') return 1;
      if (bv.startsWith('—') || bv === '') return -1;
      var an = parseFloat(av), bn = parseFloat(bv);
      if (!isNaN(an) && !isNaN(bn)) return asc ? an - bn : bn - an;
      return asc ? av.localeCompare(bv) : bv.localeCompare(av);
    });
    rows.forEach(function(r) { tbody.appendChild(r); });
    table.dataset.sortCol = col;
    table.dataset.sortDir = asc ? 'desc' : 'asc';
  }
  window.sortTable = sortTable;
})();
</script>
{% endblock %}
```

- [ ] **Step 2: Commit**

```bash
git add app/templates/signals_analytics.html
git commit -m "feat: build signals_analytics.html win rate table"
```

---

## Task 8: Signal Detail Template

**Files:**
- Modify: `app/templates/signal_detail.html`

No automated tests — verify by running the server and visiting `/signals/<id>`.

- [ ] **Step 1: Replace placeholder with full template**

Replace `app/templates/signal_detail.html`:

```html
{% extends "base.html" %}
{% block title %}Signal #{{ signal.id }} – {{ signal.symbol }}{% endblock %}

{% block content %}
<h1>Signal #{{ signal.id }} — {{ signal.symbol }} <span class="{{ signal.direction }}">{{ signal.direction | upper }}</span></h1>
<p><a href="/signals">← Back to signals</a></p>

<!-- Metadata -->
<div class="section">
  <h2>Signal Metadata</h2>
  <div class="grid">
    <div class="card"><div class="stat-label">Symbol</div><div class="stat-value">{{ signal.symbol }}</div></div>
    <div class="card"><div class="stat-label">Direction</div><div class="stat-value {{ signal.direction }}">{{ signal.direction | upper }}</div></div>
    <div class="card">
      <div class="stat-label">Confidence</div>
      {% set c = signal.confidence %}
      <div class="stat-value" style="color:{% if c >= 70 %}#6fcf6f{% elif c >= 50 %}#f2c94c{% else %}#eb5757{% endif %}">{{ c | int }}</div>
    </div>
    <div class="card"><div class="stat-label">Strategy</div><div class="stat-value">{{ signal.strategy_type }}</div></div>
    <div class="card"><div class="stat-label">Regime</div><div class="stat-value">{{ signal.regime }}</div></div>
    <div class="card"><div class="stat-label">Status</div><div class="stat-value">{{ signal.status }}</div></div>
    <div class="card">
      <div class="stat-label">Price at Signal</div>
      <div class="stat-value">{% if signal.price_at_signal %}${{ "%.2f" | format(signal.price_at_signal) }}{% else %}—{% endif %}</div>
    </div>
    <div class="card"><div class="stat-label">Time</div><div class="stat-value">{{ signal.created_at | chicago }}</div></div>
  </div>
  <div class="card" style="margin-top:12px">
    <div class="stat-label">Reasoning</div>
    <div>{{ signal.reasoning }}</div>
  </div>
</div>

<!-- Market Context -->
<div class="section">
  <h2>Market Context at Signal Time</h2>
  {% if signal.market_context %}
  {% set ctx = signal.market_context %}
  <div class="grid">
    <div class="card"><div class="stat-label">Funding Rate</div><div class="stat-value">{% if ctx.funding_rate is not none %}{{ "%.4f" | format(ctx.funding_rate * 100) }}%{% else %}—{% endif %}</div></div>
    <div class="card"><div class="stat-label">OI 1h%</div><div class="stat-value">{% if ctx.oi_change_1h_pct is not none %}{{ "%+.2f" | format(ctx.oi_change_1h_pct) }}%{% else %}—{% endif %}</div></div>
    <div class="card"><div class="stat-label">OI 4h%</div><div class="stat-value">{% if ctx.oi_change_4h_pct is not none %}{{ "%+.2f" | format(ctx.oi_change_4h_pct) }}%{% else %}—{% endif %}</div></div>
    <div class="card"><div class="stat-label">Taker Buy 1h</div><div class="stat-value">{% if ctx.taker_buy_ratio_1h is not none %}{{ "%.0f" | format(ctx.taker_buy_ratio_1h * 100) }}%{% else %}—{% endif %}</div></div>
    <div class="card"><div class="stat-label">Taker Buy 4h</div><div class="stat-value">{% if ctx.taker_buy_ratio_4h is not none %}{{ "%.0f" | format(ctx.taker_buy_ratio_4h * 100) }}%{% else %}—{% endif %}</div></div>
    <div class="card"><div class="stat-label">Long Liq 1h</div><div class="stat-value">{% if ctx.long_liq_1h_usd %}${{ "%.0f" | format(ctx.long_liq_1h_usd / 1000) }}k{% else %}—{% endif %}</div></div>
    <div class="card"><div class="stat-label">Short Liq 1h</div><div class="stat-value">{% if ctx.short_liq_1h_usd %}${{ "%.0f" | format(ctx.short_liq_1h_usd / 1000) }}k{% else %}—{% endif %}</div></div>
  </div>
  {% else %}
  <p class="muted">Market context unavailable at signal time.</p>
  {% endif %}
</div>

<!-- Outcome Timeline -->
<div class="section">
  <h2>Outcome Timeline</h2>
  {% if signal.price_at_signal is none %}
  <p class="muted">Price not recorded at signal time — outcome tracking unavailable.</p>
  {% else %}
  <table>
    <thead>
      <tr><th>Horizon</th><th>Entry Price</th><th>Check Price</th><th>Move</th><th>Result</th></tr>
    </thead>
    <tbody>
      {% for horizon in ['1h', '4h', '24h'] %}
      {% set outcome = signal.outcomes.get(horizon) %}
      <tr>
        <td>{{ horizon }}</td>
        <td>${{ "%.2f" | format(signal.price_at_signal) }}</td>
        {% if outcome %}
        <td>${{ "%.2f" | format(outcome.price_at_check) }}</td>
        <td class="{{ 'long' if outcome.pct_move >= 0 else 'short' }}">{{ "%+.2f" | format(outcome.pct_move * 100) }}%</td>
        <td>{% if outcome.direction_correct %}<span style="color:#6fcf6f">✓ Correct</span>{% else %}<span style="color:#eb5757">✗ Wrong</span>{% endif %}</td>
        {% else %}
        <td class="muted">—</td><td class="muted">—</td><td class="muted">Pending</td>
        {% endif %}
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% endif %}
</div>
{% endblock %}
```

- [ ] **Step 2: Commit**

```bash
git add app/templates/signal_detail.html
git commit -m "feat: build signal_detail.html with context and outcome timeline"
```

---

## Task 9: Link Signals Table to Detail Page + Navigation

**Files:**
- Modify: `app/templates/signals.html`
- Modify: `app/templates/base.html`

**Note:** The "Latest Signals" section in `dashboard.html` has its own symbol cells (`<td>{{ s.symbol }}</td>`) that are **not** updated here. The spec only calls out `signals.html`. If you want dashboard symbols linked too, that's a separate follow-up — but the signal detail page is fully functional either way.

- [ ] **Step 1: Update symbol cell in `app/templates/signals.html`**

Find the line rendering the symbol cell (the `<td>{{ s.symbol }}</td>` inside the signals loop) and replace it:

```html
<!-- Before -->
<td>{{ s.symbol }}</td>

<!-- After -->
<td><a href="/signals/{{ s.id }}">{{ s.symbol }}</a></td>
```

- [ ] **Step 2: Add Analytics link to nav in `app/templates/base.html`**

Find the nav links section and add the Analytics link after the Signals link:

```html
<!-- Before -->
  <a href="/signals">Signals</a>
  <a href="/orders">Orders</a>

<!-- After -->
  <a href="/signals">Signals</a>
  <a href="/signals/analytics">Analytics</a>
  <a href="/orders">Orders</a>
```

- [ ] **Step 3: Run full test suite one final time**

```bash
pytest -v
```

Expected: all green

- [ ] **Step 4: Commit**

```bash
git add app/templates/signals.html app/templates/base.html
git commit -m "feat: link signal symbol to detail page, add Analytics nav link"
```

---

## Final Verification

- [ ] Start the app: `make run` or `python app/main.py`
- [ ] Verify nav bar has "Analytics" link between Signals and Orders
- [ ] Visit `/signals/analytics` — should show empty table with column headers
- [ ] Visit `/signals` — symbol cells should be links
- [ ] Click a signal symbol — should show detail page with metadata
- [ ] Verify `/signals/99999` returns 404 (JSON response)

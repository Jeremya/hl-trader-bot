# Signal Expiry Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Automatically expire `new` signals older than 1 hour so stale market theses can't be approved.

**Architecture:** `_expire_stale_signals()` is added to `orchestrator.py` alongside the existing `_prune_old_features()` — same pattern, same file. It runs unconditionally on every market loop tick (~60s), outside the kill switch / paused guard. No new gate is needed in the approval handler: the existing atomic claim (`UPDATE WHERE status='new'`) naturally returns `rowcount=0` for expired signals.

**Tech Stack:** Python 3.11, SQLite via `app.db.database.get_db`, pytest with autouse `temp_db` fixture from `tests/conftest.py`.

---

## File Map

| File | Action | What changes |
|------|--------|-------------|
| `app/services/orchestrator.py` | Modify | Add `SIGNAL_EXPIRY_HOURS = 1` constant; add `_expire_stale_signals()`; call it in `market_data_loop()`; update ASCII diagram at lines 7-18 |
| `tests/test_signal_expiry.py` | Create | 4 tests covering expiry behavior |

---

## Task 1: Write failing tests

**Files:**
- Create: `tests/test_signal_expiry.py`

- [ ] **Step 1: Create the test file**

```python
# tests/test_signal_expiry.py
"""Tests for automatic expiry of stale 'new' signals."""
import asyncio
from datetime import datetime, timedelta, timezone

from app.db.database import get_db
from app.services.orchestrator import _expire_stale_signals


def _insert_signal(conn, status: str, hours_old: float = 0) -> int:
    """Insert a minimal signal row and return its id."""
    created_at = (
        datetime.now(timezone.utc) - timedelta(hours=hours_old)
    ).strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        "INSERT INTO signals (symbol, direction, confidence, reasoning, status, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        ("BTC", "long", 70.0, "test", status, created_at),
    )
    return cur.lastrowid


def test_expire_marks_old_new_signal():
    """A 'new' signal older than SIGNAL_EXPIRY_HOURS is set to 'expired'."""
    with get_db() as conn:
        sid = _insert_signal(conn, "new", hours_old=2)
    _expire_stale_signals()
    with get_db() as conn:
        row = conn.execute("SELECT status FROM signals WHERE id = ?", (sid,)).fetchone()
    assert row["status"] == "expired"


def test_expire_ignores_recent_signal():
    """A 'new' signal within the TTL window is left untouched."""
    with get_db() as conn:
        sid = _insert_signal(conn, "new", hours_old=0)
    _expire_stale_signals()
    with get_db() as conn:
        row = conn.execute("SELECT status FROM signals WHERE id = ?", (sid,)).fetchone()
    assert row["status"] == "new"


def test_expire_ignores_non_new_statuses():
    """Signals in terminal/other statuses are never expired regardless of age."""
    statuses = ["rejected", "executed", "blocked", "failed", "processing"]
    ids: dict[str, int] = {}
    with get_db() as conn:
        for s in statuses:
            ids[s] = _insert_signal(conn, s, hours_old=2)
    _expire_stale_signals()
    with get_db() as conn:
        for s, sid in ids.items():
            row = conn.execute("SELECT status FROM signals WHERE id = ?", (sid,)).fetchone()
            assert row["status"] == s, f"Expected {s!r} unchanged, got {row['status']!r}"


def test_approving_expired_signal_blocked():
    """Trying to approve an expired signal replies 'already processed', creates no preview."""
    from app.bot.handlers import _process_approval

    with get_db() as conn:
        sid = _insert_signal(conn, "expired", hours_old=2)

    replies: list[str] = []

    async def reply_fn(msg: str) -> None:
        replies.append(msg)

    asyncio.run(_process_approval("approve", sid, reply_fn))

    assert any("already processed" in r for r in replies), f"Unexpected replies: {replies}"
    with get_db() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM trade_previews WHERE signal_id = ?", (sid,)
        ).fetchone()[0]
    assert count == 0, "No preview should be created for an expired signal"
```

- [ ] **Step 2: Run tests — verify they fail**

```bash
python -m pytest tests/test_signal_expiry.py -v
```

Expected: 4 failures — `ImportError: cannot import name '_expire_stale_signals'`

---

## Task 2: Implement and wire up `_expire_stale_signals()`

**Files:**
- Modify: `app/services/orchestrator.py`

- [ ] **Step 3: Add `SIGNAL_EXPIRY_HOURS` constant**

In `app/services/orchestrator.py`, add the constant after the module-level variables (after `_last_alert: dict = {}`):

```python
SIGNAL_EXPIRY_HOURS = 1  # 'new' signals older than this are auto-expired
```

- [ ] **Step 4: Add `_expire_stale_signals()` function**

Add this function directly after `_prune_old_features()` (after line ~119):

```python
def _expire_stale_signals() -> None:
    """Mark 'new' signals older than SIGNAL_EXPIRY_HOURS as 'expired'.

    Called unconditionally on each market_data_loop() tick — outside the
    kill switch / paused guard so signals expire even when trading is paused.
    Those states are exactly when stale signals accumulate most.
    """
    try:
        with get_db() as conn:
            cur = conn.execute(
                "UPDATE signals SET status = 'expired'"
                " WHERE status = 'new'"
                " AND created_at < datetime('now', ?)",
                (f"-{SIGNAL_EXPIRY_HOURS} hours",),
            )
        if cur.rowcount:
            logger.info(f"Expired {cur.rowcount} stale signal(s)")
        else:
            logger.debug("_expire_stale_signals: no stale signals")
    except Exception as exc:
        logger.error(f"Failed to expire stale signals: {exc}")
```

- [ ] **Step 5: Wire the call into `market_data_loop()`**

In `market_data_loop()`, add `_expire_stale_signals()` as the first statement inside the `try:` block, **before** the `if not is_kill_switch_active()...` guard:

Before:
```python
    while _running:
        try:
            if not is_kill_switch_active() and not is_bot_paused() and settings.coinglass_configured:
```

After:
```python
    while _running:
        try:
            _expire_stale_signals()
            if not is_kill_switch_active() and not is_bot_paused() and settings.coinglass_configured:
```

- [ ] **Step 6: Update the ASCII diagram at the top of the file**

The module-level ASCII diagram (lines 7-18) must be updated to show the new call. Replace:

```python
# market_data_loop():
#
#   ┌─ every 60s ─────────────────────────────────────────────────────────────┐
#   │  if kill_switch or paused or not configured: skip                      │
#   │  if >24h since last prune: _prune_old_features()                       │
#   │  for symbol in allowed_symbols:                                         │
#   │    get_market_snapshot() → build_features() → classify_regime()         │
#   │    → _save_features() → run_strategy()                                  │
#   │    → if signal: save_signal() + send_signal_alert()                     │
#   │    → _health_cache['coinglass_ok'] = True                               │
#   │  on exception: _alert_if_new(exc) [rate-limited, 5min window]           │
#   └─────────────────────────────────────────────────────────────────────────┘
```

With:

```python
# market_data_loop():
#
#   ┌─ every 60s ─────────────────────────────────────────────────────────────┐
#   │  _expire_stale_signals()  [always, outside kill switch guard]           │
#   │  if kill_switch or paused or not configured: skip rest                 │
#   │  if >24h since last prune: _prune_old_features()                       │
#   │  for symbol in allowed_symbols:                                         │
#   │    get_market_snapshot() → build_features() → classify_regime()         │
#   │    → _save_features() → run_strategy()                                  │
#   │    → if signal: save_signal() + send_signal_alert()                     │
#   │    → _health_cache['coinglass_ok'] = True                               │
#   │  on exception: _alert_if_new(exc) [rate-limited, 5min window]           │
#   └─────────────────────────────────────────────────────────────────────────┘
```

---

## Task 3: Verify and commit

- [ ] **Step 7: Run the new tests — verify all pass**

```bash
python -m pytest tests/test_signal_expiry.py -v
```

Expected: 4 passed

- [ ] **Step 8: Run the full test suite — verify nothing is broken**

```bash
python -m pytest tests/ -q
```

Expected: all tests pass (previously 103; now 107)

- [ ] **Step 9: Commit**

```bash
git add tests/test_signal_expiry.py app/services/orchestrator.py
git commit -m "feat: auto-expire 'new' signals older than 1 hour

Adds _expire_stale_signals() to orchestrator.py, called unconditionally
on each market loop tick. Signals older than SIGNAL_EXPIRY_HOURS (1h)
and still in 'new' status are set to 'expired'. The existing atomic
claim in _process_approval() (UPDATE WHERE status='new') naturally
blocks approval of expired signals without any new code in handlers.py.

Co-Authored-By: Claude Sonnet 4.6 <noreply@anthropic.com>"
```

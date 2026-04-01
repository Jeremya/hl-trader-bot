# Signal Expiry — Design Spec

**Date:** 2026-04-01
**Status:** Approved

---

## Problem

`run_strategy()` fires a signal and the orchestrator immediately sends a Telegram alert with Approve/Reject buttons. If the user doesn't act, the signal stays in `status='new'` indefinitely. Approving a signal that fired an hour ago is dangerous — the market has moved and the entry thesis no longer holds.

---

## Goal

Automatically expire `new` signals that are older than 1 hour, making them unactionable without any user interaction.

---

## Out of Scope

- Telegram notification on expiry (silent expiry is sufficient)
- Configurable TTL via settings UI (deferred — tune the constant first; tracked in backlog)
- UI filtering by status (deferred — tracked in backlog)

---

## Design

### Constant

```python
SIGNAL_EXPIRY_HOURS = 1  # 'new' signals older than this are auto-expired
```

Lives in `app/services/orchestrator.py` alongside the existing `_last_prune_at` state and `_prune_old_features()`.

### New function

```python
def _expire_stale_signals() -> None:
    """Mark 'new' signals older than SIGNAL_EXPIRY_HOURS as 'expired'."""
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

Called **outside** the `is_kill_switch_active() / is_bot_paused()` guard — expiry must run every ~60s unconditionally, including while the bot is paused or the kill switch is active. (Those states are exactly when stale signals accumulate most.) It is **not** inside the once-per-day prune guard.

### Integration in `market_data_loop()`

```
while _running:
    _expire_stale_signals()               ← new, OUTSIDE kill switch guard
    if not kill_switch and not paused:
        if now_ts - _last_prune_at > 86400:
            _prune_old_features()         ← existing, runs daily (inside guard)
        for symbol in symbols:
            ...
```

### Approval gate

No new code required. `_process_approval()` atomically claims the signal with `UPDATE signals SET status='processing' WHERE id=? AND status='new'` and checks `rowcount==1`. An `expired` signal has `status='expired'` (not `'new'`), so `rowcount` is 0 and the handler replies `"Signal N already processed (status: expired)"` — no trade is attempted.

### Signal status state machine

```
              ┌──────────────────────────────────────┐
              │                new                   │
              └──┬────────────┬───────────┬──────────┘
                 │            │           │
           atomic│      user  │  >1h no   │
            claim│     reject │  action   │
                 ▼            ▼           ▼
           processing      rejected    expired    (terminal)
              │  │
   success │  │  │ unhandled exception
           │  ▼  ▼
           │ failed                              (terminal)
           ▼
        risk check
           │  │
     pass  │  │  fail
           ▼  ▼
       approved  blocked                         (terminal)
           │
           ▼
       executed / failed                         (terminal)
```

Note: `processing` is a transient state that lasts only as long as the approval handler executes (~seconds). The try/except in `_process_approval()` ensures it resolves to `failed` on any unhandled exception. `_expire_stale_signals()` only operates on `new` — it does not touch `processing` signals.

---

## New Signal Status

`'expired'` — terminal state, distinct from `'rejected'` (user-rejected) so analytics can differentiate stale signals from actively dismissed ones.

**Note on `approved` status:** Signals in `status='approved'` (risk checks passed, awaiting execution) are not expired — they are already past the actionable decision point. Expiry only applies to `status='new'` (pending user approval). An `approved` signal that stalls before execution is an execution concern, not an expiry concern.

---

## Files Changed

| File | Change |
|---|---|
| `app/services/orchestrator.py` | Add `SIGNAL_EXPIRY_HOURS = 1` constant; add `_expire_stale_signals()`; call it in `market_data_loop()` |
| `tests/test_signal_expiry.py` | New: 4 tests (see Test Plan) |

---

## Test Plan

| Test | Setup | Expected |
|---|---|---|
| `test_expire_marks_old_new_signal` | `new` signal created 2h ago | `status='expired'` |
| `test_expire_ignores_recent_signal` | `new` signal created 30 min ago | `status='new'` (unchanged) |
| `test_expire_ignores_non_new_statuses` | `rejected`, `executed`, `blocked`, `failed`, `processing` signals (all old) | all unchanged |
| `test_approving_expired_signal_blocked` | signal set to `expired`, user calls `_process_approval('approve', ...)` | `"already processed"` reply, no preview created |

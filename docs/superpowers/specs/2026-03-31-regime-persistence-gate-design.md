# Regime Persistence Gate — Design Spec

**Date:** 2026-03-31
**Status:** Approved
**Branch:** phase-2

---

## Problem

The strategy engine fires signals on the first tick a regime is classified as actionable (trending_bull, trending_bear, squeeze_flush). Regime classification can flip between ticks due to minor market data fluctuations — a 1-2 tick "trending" window followed by a return to range_bound. These transient flips produce low-quality entry signals that cannot be distinguished from genuine regime shifts at classification time.

The goal is quality over frequency: only fire signals when a regime has persisted for at least N consecutive ticks.

---

## Scope

**In scope:**
- New `_regime_persists(symbol, regime_value)` function in `app/strategy/engine.py`
- Gate applied to trending_bull, trending_bear, squeeze_flush regimes in `run_strategy()`
- Named constant `REGIME_PERSIST_TICKS = 3`
- Tests in `tests/test_regime_persistence.py`
- Update existing test fixtures that exercise `run_strategy()` to seed required `market_features` rows

**Out of scope:**
- Changes to regime classification logic in `app/strategy/regime.py`
- Changes to `market_features` schema or data recorded per tick
- Dynamic tuning of `REGIME_PERSIST_TICKS`
- Applying persistence gate to non-actionable regimes (range_bound, no_trade, overcrowded produce no signals)

---

## Design

### Constant

```python
REGIME_PERSIST_TICKS = 3  # consecutive ticks required before firing a signal
```

Lives in `engine.py` alongside `SIGNAL_COOLDOWN_HOURS` and `MIN_EMIT_CONFIDENCE`.

3 ticks at ~60s/tick = ~3 minutes of persistence required. Filters 1-2 tick transient flips while still catching genuine regime shifts within a few minutes.

### New function

```python
def _regime_persists(symbol: str, regime_value: str, n: int = REGIME_PERSIST_TICKS) -> bool:
    """Return True only if the last n market_features rows for symbol all show regime_value."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT regime FROM market_features WHERE symbol = ? ORDER BY captured_at DESC LIMIT ?",
            (symbol, n)
        ).fetchall()
    if len(rows) < n:
        return False
    return all(row["regime"] == regime_value for row in rows)
```

Opens its own connection via `get_db()` — the same pattern used by `_has_open_position()` in `engine.py`. No `conn` argument is passed from `run_strategy()`. Uses the existing index on `market_features(symbol, captured_at)` — no schema changes required.

**Write-order dependency:** In `market_data_loop()`, `_save_features()` is called on line 144 and `run_strategy()` on line 154 — features are persisted to `market_features` before `_regime_persists()` queries them. The current tick's regime IS included in the N rows.

### Integration in `run_strategy()`

```python
# Module-level constant (alongside SIGNAL_COOLDOWN_HOURS, MIN_EMIT_CONFIDENCE):
ACTIONABLE_REGIMES = frozenset({"trending_bull", "trending_bear", "squeeze_flush"})

# NEW code to add after classify_regime() call, before score_trend():
if regime_result.regime.value in ACTIONABLE_REGIMES:
    if not _regime_persists(features.symbol, regime_result.regime.value):
        return None   # ← new gate

# existing code (unchanged):
signal = score_trend(features, regime_result)
if not signal:
    signal = score_reversal(features, regime_result)
# ... confidence gate, _mark_cooldown(), return signal
```

`regime_result.regime.value` is passed — a plain `str` (`"trending_bull"`) matching the `TEXT` stored in `market_features.regime`. `Regime` is a `str` subclass enum so direct comparison would also work, but `.value` is explicit.

**Note:** The current `run_strategy()` has no `if regime in (...)` guard before scoring — scoring modules receive `RegimeResult` and decide themselves. The new gate is a new early-return inserted between `classify_regime()` and `score_trend()`.

`save_signal()` is called by `market_data_loop()` in the orchestrator, not inside `run_strategy()`. The gate returns `None` early from `run_strategy()`, which the orchestrator already handles as "no signal."

The gate is placed after `classify_regime()` and before scoring. This preserves the regime value stored in `market_features` at each tick (used for analytics) — no data is withheld from the DB, only the signal is suppressed.

---

## Edge Cases

| Scenario | Behavior |
|---|---|
| Fresh start / cold DB — fewer than 3 rows for symbol | Returns `False`. No signal fires until 3 ticks accumulated. Acceptable: system just started, caution is correct. |
| App downtime gap — last 3 rows span a 30-minute gap | Gate checks last N regime values regardless of timestamp gaps. Recency is not checked — accepted risk. A theoretical false positive on restart is possible if regime reverted during downtime but the last 3 stored rows still show the old actionable regime. However, `run_strategy()` calls `classify_regime()` on fresh live data first — if the regime has reverted, `classify_regime()` returns a non-actionable result and the gate is never reached. The false-positive path requires the regime to still be actionable on the first post-restart tick AND the last 3 stored rows to all agree — an unlikely coincidence. Timestamp recency check is deferred. |
| Regime flip mid-gate — rows (newest first) `[trending_bull, range_bound, trending_bull]` | Returns `False`. After next `trending_bull` tick, newest 3 are `[trending_bull, trending_bull, range_bound]` — still `False`. After one more `trending_bull` tick: `[trending_bull, trending_bull, trending_bull]` — `True`. Signal fires only after 3 consecutive matching ticks. |
| Symbol with no rows in `market_features` | Treated as fresh start — returns `False`. |

---

## Files Changed

| File | Change |
|---|---|
| `app/strategy/engine.py` | Add `REGIME_PERSIST_TICKS = 3` constant; add `_regime_persists()` function; call gate in `run_strategy()` after `classify_regime()` for actionable regimes |
| `tests/test_regime_persistence.py` | New: unit tests for `_regime_persists()` and integration tests for `run_strategy()` gate behavior |
| `tests/test_engine.py` | Update fixtures: seed 3 `market_features` rows per symbol for every test that exercises `run_strategy()` — without this the persistence gate will return `False` and all existing signal tests will fail |
| `tests/test_signal_outcomes.py` | Seed 3 `market_features` rows per symbol for the two tests at lines ~116 and ~148 (`test_save_signal_persists_price_at_signal` and `test_save_signal_price_defaults_to_none`) which call `run_strategy()` and assert a signal is returned. |

---

## Test Plan

### `tests/test_regime_persistence.py`

**Unit tests for `_regime_persists()`:**

| Test | Setup | Expected |
|---|---|---|
| `test_persists_returns_true` | 3 rows all `trending_bull` | `True` |
| `test_persists_returns_false_mixed` | rows `[trending_bull, range_bound, trending_bull]` | `False` |
| `test_persists_returns_false_insufficient_rows` | only 2 rows, both `trending_bull` | `False` |
| `test_persists_returns_false_no_rows` | empty `market_features` | `False` |
| `test_persists_uses_most_recent_n_rows` | 5 rows in DB, oldest 2 are different regime, newest 3 are same | `True` |
| `test_persists_different_symbol_ignored` | 3 rows for ETH, 0 for BTC | `False` for BTC |

**Integration tests for `run_strategy()`:**

| Test | Setup | Expected |
|---|---|---|
| `test_signal_blocked_when_regime_not_persisted` | regime=trending_bull, only 2 matching rows in features | no signal |
| `test_signal_fires_when_regime_persists` | regime=trending_bull, 3 matching rows, confidence meets threshold | signal generated |
| `test_squeeze_flush_signal_blocked_when_not_persisted` | regime=squeeze_flush, only 2 matching rows | no signal |
| `test_non_actionable_regime_returns_none_without_features` | regime=range_bound, 0 rows in `market_features` | `run_strategy()` returns `None` (behavioral — does not rely on internal call verification) |

### Fixture update pattern for `tests/test_engine.py`

Tests that assert a signal IS returned must seed 3 `market_features` rows for the symbol before calling `run_strategy()`. Tests that assert `None` is returned due to a non-actionable regime (e.g., `flat_features()` → `range_bound`) do NOT need seeding — the gate is never reached for non-actionable regimes.

Add a helper and use it inside a `with get_db() as conn:` block so inserts are committed and visible to `_regime_persists()` (which opens its own connection):

```python
def _seed_features(conn, symbol: str, regime: str, n: int = 3) -> None:
    for i in range(n):
        conn.execute(
            "INSERT INTO market_features (symbol, regime, captured_at) VALUES (?, ?, ?)",
            (symbol, regime, f"2026-01-01T00:00:{i:02d}Z")
        )

# usage in each test that asserts a signal is returned:
with get_db() as conn:
    _seed_features(conn, "BTC", "trending_bull")
```

The `with get_db() as conn:` block commits on exit. Seeding outside this block on a bare connection will leave rows uncommitted and invisible to `_regime_persists()`.

**Important: `test_no_signal_when_simulated_order_exists`** calls `run_strategy()` for both BTC (blocked by open order) and ETH (expected to fire a signal). BTC hits `_has_open_position()` before the gate, so no seeding needed for BTC. ETH reaches the gate and needs 3 rows seeded:

```python
with get_db() as conn:
    _seed_features(conn, "ETH", "trending_bull")
```

**For `tests/test_signal_outcomes.py`:** The two affected tests use `tmp_path` + `monkeypatch` to redirect to an isolated DB. Call `_seed_features` inside the `with get_db() as conn:` block **after** `init_db()` within the test body, while the monkeypatch is active — this ensures rows go into the patched DB, not the default one.

---

## Not In Scope (explicitly deferred)

- **Dynamic `REGIME_PERSIST_TICKS` tuning** — constant is sufficient until outcome data shows whether 3 is right or not
- **Per-regime tick thresholds** — e.g., squeeze_flush requiring fewer ticks than TRENDING. Deferred; gate applies uniformly for simplicity
- **Backfilling signal quality** — historical signals predate this feature; no retroactive analysis

# Signal Outcome Tracking — Design Spec

**Date:** 2026-03-19
**Status:** Approved
**Branch:** phase-2

---

## Problem

The system fires entry signals but has no way to know if they were any good. Three concrete symptoms:
1. Signals go quiet for hours (OVERCROWDED regime blocking)
2. When signals do fire, there's no feedback on whether price moved the right direction
3. Confidence thresholds and regime filters are tuned by intuition, not data

The goal is visibility first: measure signal quality before adding new signal types or tuning thresholds.

---

## Scope

**In scope:**
- Track price at signal time
- Record whether direction was correct at 1h, 4h, and 24h horizons
- Win rate analytics page grouped by strategy, regime, direction, confidence band
- Per-signal detail page with full market context and outcome timeline

**Out of scope:**
- Automatic threshold adjustment
- New signal types
- Signals that were rejected, blocked, or never acted on (only status = 'executed' or 'approved')
- Backtesting engine
- Time-series animation or step-through replay

---

## Data Model

### New column on `signals`

```sql
ALTER TABLE signals ADD COLUMN price_at_signal REAL;
```

- Populated in `save_signal(signal, price=None)` when price is available.
- If price is None (API error, rate limit), column stores NULL. Signal still fires normally; outcome tracking is silently skipped. This is best-effort.
- Historical signals have NULL and are permanently untracked. No backfill performed.
- Migration runs via the existing `_migrate_*` pattern in `database.py` — idempotent, runs at startup via `init_db()`.

### New table: `signal_outcomes`

```sql
CREATE TABLE signal_outcomes (
    id                INTEGER PRIMARY KEY,
    signal_id         INTEGER NOT NULL REFERENCES signals(id) ON DELETE CASCADE,
    horizon           TEXT NOT NULL CHECK (horizon IN ('1h', '4h', '24h')),
    price_at_check    REAL,
    pct_move          REAL,
    direction_correct INTEGER CHECK (direction_correct IN (0, 1)),  -- NULL if price unavailable
    checked_at        TIMESTAMP DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),  -- explicit UTC
    UNIQUE(signal_id, horizon)
);

CREATE INDEX idx_signal_outcomes_signal_id ON signal_outcomes(signal_id);
CREATE INDEX idx_signals_symbol_created ON signals(symbol, created_at);
```

`pct_move` is signed: `(price_at_check - price_at_signal) / price_at_signal`. For a short signal, `direction_correct = 1` when `pct_move < 0`. `direction_correct` is NULL only when `price_at_check` is unavailable (not a normal case — price always comes from the in-loop current price).

---

## Outcome Checking Logic

A new function `_check_signal_outcomes(symbol, current_price)` runs inside `market_data_loop` for each symbol, alongside `_update_dry_run_pnl`. No new background loop.

**"Acted-on signals"** = `status IN ('executed', 'approved')`. Signals in any other status (new, rejected, blocked, failed) are permanently skipped — there is no outcome to measure on a trade that was never taken.

**Timing:** Loop runs every ~60s. A "1h outcome" is recorded on the first tick after `created_at + 1h` elapses — up to ~60s late. This imprecision is acceptable; the label means "checked after at least N hours."

**Downtime / API errors:** If the loop is down or `market_data_loop` errors for a symbol, outcomes for that symbol stall. They are recorded on the next successful tick — delay is bounded by the outage duration plus one loop interval. Outcomes are never permanently lost unless `price_at_signal` was NULL.

**Algorithm:**

```python
HORIZON_DELTAS = {'1h': timedelta(hours=1), '4h': timedelta(hours=4), '24h': timedelta(hours=24)}

for horizon, delta in HORIZON_DELTAS.items():
    cutoff = datetime.now(timezone.utc) - delta
    rows = conn.execute("""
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
    """, (symbol, cutoff.isoformat(), horizon)).fetchall()

    for row in rows:
        pct_move = (current_price - row['price_at_signal']) / row['price_at_signal']
        correct = 1 if (row['direction'] == 'long' and pct_move > 0) \
                    or (row['direction'] == 'short' and pct_move < 0) else 0
        conn.execute(
            "INSERT OR IGNORE INTO signal_outcomes "
            "(signal_id, horizon, price_at_check, pct_move, direction_correct) "
            "VALUES (?, ?, ?, ?, ?)",
            (row['id'], horizon, current_price, pct_move, correct)
        )
```

`INSERT OR IGNORE` targets the `UNIQUE(signal_id, horizon)` constraint — safe against duplicate calls.

---

## Win Rate Analytics Page

**Route:** `GET /signals/analytics`
**Auth:** No authentication — consistent with the rest of the app.

Win rate table grouped by `(strategy_type, regime, direction, confidence_band)`. The `regime` and `confidence` columns are on the `signals` table, populated at save time.

Confidence banding done in Python post-query:
```python
WIN_RATE_MIN_SAMPLE = 3  # named constant in database.py

def _conf_band(conf):
    if conf is None: return 'unknown'
    if conf >= 70: return '70+'
    if conf >= 50: return '50–69'
    return '0–49'
```

NULL regime values are grouped as `'unknown'` — they appear as their own row, not silently merged.

Win rate calculations filter out rows where `direction_correct IS NULL`. Sample count is always shown alongside the win rate percentage so small samples are visible.

**Sort:** Client-side via ~15 lines of inline JS. NULL/`—` values sort to the bottom.

| Strategy | Regime | Direction | Conf Band | Signals | 1h Win% (n) | 4h Win% (n) | 24h Win% (n) |
|---|---|---|---|---|---|---|---|
| trend | trending_bull | long | 70+ | 12 | 67% (9) | 75% (8) | — (<3) |
| reversal | squeeze_flush | long | 50–69 | 4 | — (<3) | — (<3) | — (<3) |

---

## Signal Detail Page

**Route:** `GET /signals/<id>`
**Auth:** No authentication — consistent with the rest of the app.
**404:** Returns 404 with "Signal not found" for invalid IDs.

**Market context join:** Joined from `market_features` using the row with the nearest `captured_at` within `settings.coinglass_poll_interval * 2` seconds of `signal.created_at`. `routes.py` already imports `settings`, so this is `settings.coinglass_poll_interval * 2` at query time — no hardcoded constant. If no match, the market context section displays "Market context unavailable at signal time."

**NULL price_at_signal:** If the signal has no `price_at_signal`, the outcome timeline section displays "Price not recorded at signal time — outcome tracking unavailable" (not "Pending").

Shows:
1. **Signal metadata** — symbol, direction, confidence, strategy type, regime, reasoning, created_at, price_at_signal
2. **Market context at signal time** — funding rate, OI 1h/4h%, taker buy ratio 1h/4h, long/short liq USD
3. **Outcome timeline** — for each horizon (1h, 4h, 24h):
   - Price at signal → price at check, % move (color-coded), Correct ✓ / Wrong ✗
   - `Pending` if horizon not yet elapsed
   - `Unavailable` if `price_at_signal` is NULL

**`signals.html` update:** Symbol cell becomes `<a href="/signals/{{ s.id }}">{{ s.symbol }}</a>`.

---

## Files Changed

| File | Change |
|---|---|
| `app/db/database.py` | Add `PRAGMA foreign_keys = ON` to `get_db()` (required for `ON DELETE CASCADE` to take effect — SQLite disables FK enforcement by default). `_migrate_signal_outcomes_table()` (table + indexes + `price_at_signal` column via `ALTER TABLE`), `get_win_rate_stats()` aggregation query, `get_signal_detail()` join query, `WIN_RATE_MIN_SAMPLE = 3` constant |
| `app/db/models.py` | Add `SignalOutcome` dataclass (signal_id, horizon, price_at_check, pct_move, direction_correct, checked_at) |
| `app/services/orchestrator.py` | Add `_check_signal_outcomes(symbol, price)`, call after `_update_dry_run_pnl` in `market_data_loop`; pass `market_data.price` to `save_signal()` |
| `app/strategy/engine.py` | `save_signal(signal, price=None)` — add `price` param, persist as `price_at_signal` |
| `app/api/routes.py` | Add `GET /signals/analytics` and `GET /signals/<id>` routes with 404 handling |
| `app/templates/signals_analytics.html` | New: win rate table with sample counts and client-side sort |
| `app/templates/signal_detail.html` | New: metadata + market context + outcome timeline |
| `app/templates/signals.html` | Symbol cell links to `/signals/<id>` |

---

## Not In Scope (explicitly deferred)

- **Automatic threshold tuning** — win rate data comes first; manual tuning follows
- **New signal types** — direction-aware OVERCROWDED, momentum, volume surge — deferred until outcome data informs gaps
- **Dynamic position sizing** — deferred until signal quality baseline is established
- **Backtesting** — out of scope per CLAUDE.md non-goals
- **Rejected/blocked signal tracking** — no outcome to measure on untaken trades

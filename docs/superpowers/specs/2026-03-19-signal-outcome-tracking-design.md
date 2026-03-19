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

## Scope

**In scope:**
- Track price at signal time
- Record whether direction was correct at 1h, 4h, and 24h horizons
- Win rate analytics page grouped by strategy, regime, direction, confidence band
- Per-signal detail/replay page with full market context and outcomes

**Out of scope:**
- Automatic threshold adjustment (measure first, tune manually)
- New signal types (designed after win-rate data exists)
- Signals that were rejected or blocked (only acted-on signals tracked)
- Backtesting engine

---

## Data Model

### New column on `signals`

```sql
ALTER TABLE signals ADD COLUMN price_at_signal REAL;
```

Populated in `save_signal()` — `market_data.price` is available in `market_data_loop` at the moment a signal is generated.

### New table: `signal_outcomes`

```sql
CREATE TABLE signal_outcomes (
    id              INTEGER PRIMARY KEY,
    signal_id       INTEGER NOT NULL REFERENCES signals(id),
    horizon         TEXT NOT NULL,         -- '1h', '4h', '24h'
    price_at_check  REAL,
    pct_move        REAL,                  -- signed: (price_at_check - price_at_signal) / price_at_signal
    direction_correct INTEGER,             -- 1 = correct, 0 = wrong
    checked_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(signal_id, horizon)             -- one row per signal per horizon
);
```

`pct_move` is signed. For a short signal, `direction_correct = 1` when `pct_move < 0`.

---

## Outcome Checking Logic

A new function `_check_signal_outcomes(symbol, current_price)` is called inside the existing `market_data_loop` for every symbol, alongside the existing `_update_dry_run_pnl` call. No new background loop.

```
For each horizon in ['1h', '4h', '24h']:
  Query signals WHERE:
    symbol = <symbol>
    status IN ('executed', 'approved')
    price_at_signal IS NOT NULL
    created_at <= now - horizon_duration
    NOT EXISTS (SELECT 1 FROM signal_outcomes WHERE signal_id = signals.id AND horizon = <horizon>)

  For each matching signal:
    pct_move = (current_price - price_at_signal) / price_at_signal
    direction_correct = 1 if (direction='long' AND pct_move > 0)
                          or (direction='short' AND pct_move < 0)
                        else 0
    INSERT INTO signal_outcomes (signal_id, horizon, price_at_check, pct_move, direction_correct)
```

Signals with `price_at_signal IS NULL` (generated before this feature) are skipped silently.

---

## Win Rate Analytics Page

**Route:** `GET /signals/analytics`

Aggregated query grouped by `(strategy_type, regime, direction, confidence_band)`:

| Strategy | Regime | Direction | Conf Band | Signals | 1h Win% | 4h Win% | 24h Win% |
|---|---|---|---|---|---|---|---|
| trend | trending_bull | long | 70+ | 12 | 67% | 75% | 58% |
| reversal | squeeze_flush | long | 50–69 | 4 | 50% | 25% | — |

Rules:
- Confidence bands: `0–49`, `50–69`, `70+`
- Rows with fewer than 3 outcomes for a horizon show `—` (insufficient sample)
- Rows are sortable by win rate

---

## Signal Detail / Replay Page

**Route:** `GET /signals/<id>`

Reachable by clicking any row in the signals table. Shows:

1. **Signal metadata** — symbol, direction, confidence, strategy type, regime, reasoning, created_at
2. **Market context at signal time** — joined from `market_features` by `(symbol, nearest captured_at)`: funding rate, OI 1h/4h%, taker buy ratio 1h/4h, long/short liq USD
3. **Outcome timeline** — for each horizon (1h, 4h, 24h):
   - Price at signal → price at check
   - % move (signed)
   - Correct/Wrong badge
   - `—` if outcome not yet recorded (horizon not elapsed)

No new data fetching — all data comes from `signals`, `signal_outcomes`, and `market_features` tables.

---

## Files Changed

| File | Change |
|---|---|
| `app/db/database.py` | Add `_migrate_signal_outcomes_table()`, `price_at_signal` column migration, `get_win_rate_stats()` aggregation query, `get_signal_detail()` join query |
| `app/db/models.py` | Add `SignalOutcome` dataclass |
| `app/services/orchestrator.py` | Add `_check_signal_outcomes(symbol, price)`, call it in `market_data_loop` |
| `app/strategy/engine.py` | Pass `price` into `save_signal()` to populate `price_at_signal` |
| `app/api/routes.py` | Add `GET /signals/analytics` and `GET /signals/<id>` routes |
| `app/templates/signals_analytics.html` | New: win rate table |
| `app/templates/signal_detail.html` | New: replay inspector |
| `app/templates/signals.html` | Make each row link to `/signals/<id>` |

---

## Not In Scope (explicitly deferred)

- **Automatic threshold tuning** — win rate data comes first; manual tuning follows
- **New signal types** — direction-aware OVERCROWDED, momentum, volume surge — deferred until outcome data informs which gaps to fill
- **Dynamic position sizing** — deferred until signal quality baseline is established
- **Backtesting** — out of scope per CLAUDE.md non-goals
- **Signals that were rejected/blocked** — tracking only acted-on signals; rejected signals have no outcome to measure

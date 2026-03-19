"""SQLite database management - init, queries, and context manager."""

import json
import logging
import sqlite3
from contextlib import contextmanager
from typing import Generator, Optional

from app.config import settings

logger = logging.getLogger(__name__)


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


def init_db() -> None:
    """Create all tables if they do not exist."""
    with get_db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS settings (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS signals (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol           TEXT    NOT NULL,
                direction        TEXT    NOT NULL,
                confidence       REAL    NOT NULL,
                reasoning        TEXT    NOT NULL,
                invalidation_price REAL,
                suggested_size   REAL,
                status           TEXT DEFAULT 'new',
                created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS trade_previews (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                signal_id        INTEGER REFERENCES signals(id),
                symbol           TEXT NOT NULL,
                side             TEXT NOT NULL,
                size             REAL NOT NULL,
                price            REAL,
                mode             TEXT NOT NULL,
                risk_check_passed INTEGER NOT NULL,
                risk_notes       TEXT,
                approval_status  TEXT DEFAULT 'pending',
                created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS orders (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                preview_id        INTEGER REFERENCES trade_previews(id),
                symbol            TEXT NOT NULL,
                side              TEXT NOT NULL,
                size              REAL NOT NULL,
                price             REAL,
                mode              TEXT NOT NULL,
                exchange_order_id TEXT,
                status            TEXT NOT NULL,
                error_message     TEXT,
                created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS positions_snapshot (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol        TEXT NOT NULL,
                size          REAL NOT NULL,
                entry_price   REAL NOT NULL,
                unrealized_pnl REAL,
                mode          TEXT NOT NULL,
                captured_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS events (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                message    TEXT NOT NULL,
                data       TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS daily_risk_state (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                date         TEXT NOT NULL UNIQUE,
                realized_pnl REAL    DEFAULT 0,
                trade_count  INTEGER DEFAULT 0,
                last_stop_at TIMESTAMP,
                updated_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS market_features (
                id                 INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol             TEXT NOT NULL,
                funding_rate       REAL,
                oi_usd             REAL,
                oi_change_1h_pct   REAL,
                oi_change_4h_pct   REAL,
                taker_buy_ratio_1h REAL,
                taker_buy_ratio_4h REAL,
                long_liq_1h_usd    REAL,
                short_liq_1h_usd   REAL,
                regime             TEXT,
                captured_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        _migrate_signals_table(conn)
        _migrate_orders_table(conn)
        _migrate_market_features_table(conn)
        _migrate_signal_outcomes_table(conn)
    logger.info("Database initialized")


# ---------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------

def _migrate_signals_table(conn) -> None:
    """Add new columns to signals table if they don't exist (SQLite migration)."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(signals)").fetchall()}
    new_cols = {
        "strategy_type":   "TEXT DEFAULT 'unknown'",
        "regime":          "TEXT DEFAULT 'unknown'",
        "take_profit_idea": "REAL",
    }
    for col, typedef in new_cols.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE signals ADD COLUMN {col} {typedef}")


def _migrate_orders_table(conn) -> None:
    """Add close_price and pnl columns to orders if they don't exist."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(orders)").fetchall()}
    new_cols = {
        "close_price": "REAL",
        "pnl":         "REAL",
    }
    for col, typedef in new_cols.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE orders ADD COLUMN {col} {typedef}")


def _migrate_market_features_table(conn) -> None:
    """Add composite index on (symbol, captured_at) for market_features if not exists."""
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_market_features_symbol_time "
        "ON market_features (symbol, captured_at)"
    )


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


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def log_event(event_type: str, message: str, data: Optional[dict] = None) -> None:
    """Insert a structured event into the events table."""
    with get_db() as conn:
        conn.execute(
            "INSERT INTO events (event_type, message, data) VALUES (?, ?, ?)",
            (event_type, message, json.dumps(data) if data else None),
        )


def get_setting(key: str, default: str = "") -> str:
    """Retrieve a persisted setting value."""
    with get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    """Upsert a setting value."""
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
            (key, value),
        )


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


def get_pnl_summary(chicago_tz) -> dict:
    """Unrealized PnL from open positions + today's realized PnL."""
    from datetime import datetime
    today = datetime.now(chicago_tz).date().isoformat()
    with get_db() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(unrealized_pnl), 0) as total FROM positions_snapshot"
        ).fetchone()
        unrealized = row["total"] if row else 0.0
        row = conn.execute(
            "SELECT realized_pnl, trade_count FROM daily_risk_state WHERE date = ?", (today,)
        ).fetchone()
        realized = row["realized_pnl"] if row else 0.0
        trade_count = row["trade_count"] if row else 0
    return {"unrealized": unrealized, "realized": realized, "trade_count": trade_count}

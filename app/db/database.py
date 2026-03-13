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

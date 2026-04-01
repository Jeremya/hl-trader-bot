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

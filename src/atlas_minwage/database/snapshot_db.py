from datetime import datetime, timezone
import json
import sqlite3

from .db import closing, _connect

_COLUMNS = "id, source, url, fetched_at, content_hash, text, data"

def latest_snapshot(source: str) -> sqlite3.Row | None:
    with closing(_connect()) as conn:
        return conn.execute(
            "SELECT * FROM snapshots WHERE source = ? ORDER BY id DESC LIMIT 1",
            (source,),
        ).fetchone()


def save_snapshot(source, url, content_hash, text, raw_html, data: dict) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute(
            "INSERT INTO snapshots (source, url, fetched_at, content_hash, text, raw_html, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (source, url, datetime.now(timezone.utc).isoformat(), content_hash,
             text, raw_html, json.dumps(data)),
        )

def list_snapshots(source: str | None = None, limit: int = -1) -> list[dict]:
    """Newest first. A limit of -1 means no limit."""
    with closing(_connect()) as conn:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM snapshots "
            "WHERE (? IS NULL OR source = ?) ORDER BY id DESC LIMIT ?",
            (source, source, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def all_snapshots() -> list[dict]:
    """Every saved snapshot, newest first."""
    with closing(_connect()) as conn:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM snapshots ORDER BY id DESC"
        ).fetchall()
    return [dict(row) for row in rows]

def snapshot_with_previous(snapshot_id: int) -> tuple:
    with closing(_connect()) as conn:
        current = conn.execute("SELECT * FROM snapshots WHERE id = ?", (snapshot_id,)).fetchone()
        previous = current and conn.execute(
            "SELECT * FROM snapshots WHERE source = ? AND id < ? ORDER BY id DESC LIMIT 1",
            (current["source"], snapshot_id)).fetchone()
    return current, previous
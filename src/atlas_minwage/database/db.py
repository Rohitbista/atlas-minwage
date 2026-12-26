"""SQLite storage for page snapshots."""
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parents[3] / "data" / "atlas.db"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(_connect()) as conn, conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                url TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                text TEXT NOT NULL,
                raw_html TEXT NOT NULL
            )"""
        )


def latest_snapshot(source: str) -> sqlite3.Row | None:
    with closing(_connect()) as conn:
        return conn.execute(
            "SELECT * FROM snapshots WHERE source = ? ORDER BY id DESC LIMIT 1",
            (source,),
        ).fetchone()


def save_snapshot(source: str, url: str, content_hash: str, text: str, raw_html: str) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute(
            "INSERT INTO snapshots (source, url, fetched_at, content_hash, text, raw_html) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (source, url, datetime.now(timezone.utc).isoformat(), content_hash, text, raw_html),
        )

"""SQLite storage for page snapshots."""
import sqlite3
from contextlib import closing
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
        columns = [row["name"] for row in conn.execute("PRAGMA table_info(snapshots)")]
        if "data" not in columns:
            conn.execute("ALTER TABLE snapshots ADD COLUMN data TEXT")
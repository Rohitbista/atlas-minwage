from .db import closing, _connect

_COLUMNS = "id, source, url, fetched_at, content_hash, text"


def latest_snapshots() -> list[dict]:
    """Newest snapshot for each source."""
    with closing(_connect()) as conn:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM snapshots "
            "WHERE id IN (SELECT MAX(id) FROM snapshots GROUP BY source) "
            "ORDER BY id DESC"
        ).fetchall()
    return [dict(row) for row in rows]


def all_snapshots() -> list[dict]:
    """Every saved snapshot, newest first."""
    with closing(_connect()) as conn:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM snapshots ORDER BY id DESC"
        ).fetchall()
    return [dict(row) for row in rows]
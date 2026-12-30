import difflib
import json

from .parser import parse_page
from atlas_minwage.database.snapshot_db import list_snapshots, snapshot_with_previous

def diff_text(old: str, new: str) -> str:
    return "\n".join(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=1))

def get_diff(snapshot_id: int) -> dict | None:
    """What changed since the previous snapshot of the same source."""
    current, previous = snapshot_with_previous(snapshot_id)
    if current is None:
        return None
    return {"snapshot_id": snapshot_id, "previous_snapshot_id": previous and previous["id"],
            "diff": diff_text(previous["text"], current["text"]) if previous else None}

def _present(row: dict) -> dict:
    text = row.pop("text")
    if row["data"]:
        row["data"] = json.loads(row["data"])
    else:  # saved before the data column existed
        try:
            row["data"] = parse_page(text)
        except ValueError as error:
            row["data"] = {"parse_error": str(error)}
    return row

def get_latest(source: str) -> dict | None:
    rows = list_snapshots(source, limit=1)
    return _present(rows[0]) if rows else None


def get_history(source: str | None = None) -> list[dict]:
    return [_present(row) for row in list_snapshots(source)]
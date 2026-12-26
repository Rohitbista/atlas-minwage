from atlas_minwage.database.snapshot_db import latest_snapshots, all_snapshots


def get_latest() -> list[dict]:
    return latest_snapshots()


def get_history() -> list[dict]:
    return all_snapshots()
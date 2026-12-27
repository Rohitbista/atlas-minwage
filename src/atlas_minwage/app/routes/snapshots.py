from fastapi import APIRouter, HTTPException
from enum import Enum  # add to imports

from atlas_minwage.services import snapshots

router = APIRouter()

class Source(str, Enum):
    federal = "federal"
    bellwether = "bellwether"

@router.get("/")
def all_history():
    return snapshots.get_history()


@router.get("/{source}")
def source_history(source: Source):
    return snapshots.get_history(source.value)


@router.get("/{source}/latest")
def source_latest(source: Source):
    snapshot = snapshots.get_latest(source.value)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="No snapshot saved yet")
    return snapshot

@router.get("/{snapshot_id}/diff")
def snapshot_diff(snapshot_id: int):
    diff = snapshots.get_diff(snapshot_id)
    if diff is None:
        raise HTTPException(status_code=404, detail="No such snapshot")
    return diff
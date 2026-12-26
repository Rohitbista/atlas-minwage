from fastapi import APIRouter

from atlas_minwage.services import snapshots

router = APIRouter()

@router.get("/latest")
def latest_snapshot():
    return snapshots.get_latest()


@router.get("")
def snapshot_history():
    return snapshots.get_history()
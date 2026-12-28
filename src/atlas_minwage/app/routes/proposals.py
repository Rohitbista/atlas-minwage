from enum import Enum

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from atlas_minwage.database import compliance_db as cdb
from atlas_minwage.services import review, snapshots

router = APIRouter()

class Status(str, Enum):
    DISCOVERED = "DISCOVERED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    SUPERSEDED = "SUPERSEDED"
    WITHDRAWN = "WITHDRAWN"


class Decision(BaseModel):
    reviewer: str = Field(min_length=1)
    note: str | None = None


@router.get("/")
def list_proposals(status: Status | None = None):
    return cdb.get_proposals(status.value if status else None)


@router.get("/{proposal_id}")
def get_proposal(proposal_id: int):
    proposal = cdb.get_proposal(proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail="No such proposal")
    proposal["diff"] = snapshots.get_diff(proposal["snapshot_id"])
    return proposal


def _decide(proposal_id: int, approve: bool, body: Decision):
    try:
        return review.decide(proposal_id, approve, body.reviewer, body.note)
    except review.NotReviewable as error:
        raise HTTPException(status_code=409, detail=str(error))


@router.post("/{proposal_id}/approve")
def approve(proposal_id: int, body: Decision):
    return _decide(proposal_id, True, body)


@router.post("/{proposal_id}/reject")
def reject(proposal_id: int, body: Decision):
    return _decide(proposal_id, False, body)

import csv
import io
from datetime import date

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

from atlas_minwage.database import compliance_db as cdb
from atlas_minwage.services import evaluation, review

router = APIRouter()

CSV_COLUMNS = [
    "employee_id", "evaluation_date", "work_jurisdiction", "actual_hourly_wage", "currency",
    "controlling_minimum", "controlling_jurisdiction", "controlling_rule_version", "decision",
    "below_approved_minimum", "hourly_shortfall", "weekly_underpayment", "source_url",
    "candidate_rules", "inputs", "evidence", "trace", "evaluated_at",
]

class Withdrawal(BaseModel):
    reviewer: str = Field(min_length=1)
    note: str = Field(min_length=1)

def _flat(row: dict) -> dict:
    """Lists and objects as readable text for CSV."""
    return row | {
        "trace": "; ".join(row["trace"]),
        "candidate_rules": "; ".join(f"{r['jurisdiction']} v{r['version']} {r['amount']} from "
                                     f"{r['effective_date']}" for r in row["candidate_rules"]),
        "inputs": "; ".join(f"{k}={v}" for k, v in row.get("inputs", {}).items()),
    }

@router.get("/rules")
def rules():
    return cdb.get_registry()

@router.post("/rules/{rule_id}/withdraw")
def withdraw_rule(rule_id: int, body: Withdrawal):
    try:
        return review.withdraw(rule_id, body.reviewer, body.note)
    except review.NotReviewable as error:
        raise HTTPException(status_code=409, detail=str(error))

@router.post("/employees/import")
def import_employees():
    """Load the dataset from data/. The request cannot choose a file path."""
    try:
        return {"imported": evaluation.import_employees()}
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Put the dataset at {evaluation.default_dataset()}")

@router.post("/evaluations/run")
def run(day: date | None = None):
    return evaluation.run(day)

@router.get("/evaluations")
def results(day: date | None = None, format: str = "json"):
    rows = evaluation.latest_results(day or evaluation.today())
    if format != "csv":
        return rows
    out = io.StringIO()
    writer = csv.DictWriter(out, CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(_flat(row) for row in rows)
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=compliance.csv"})

@router.get("/employees/{employee_id}/history")
def history(employee_id: str):
    return evaluation.history(employee_id)

@router.get("/flags")
def flags(open_only: bool = True):
    return cdb.query("SELECT * FROM flags WHERE (? = 0 OR closed_at IS NULL) ORDER BY id",
                     (int(open_only),))

@router.get("/sources/health")
def source_health():
    return cdb.query("SELECT * FROM source_health")
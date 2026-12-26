import csv
import io
from datetime import date

from fastapi import APIRouter, HTTPException, Response

from atlas_minwage.database import compliance_db as cdb
from atlas_minwage.services import evaluation

router = APIRouter()

CSV_COLUMNS = [
    "employee_id", "evaluation_date", "work_jurisdiction", "actual_hourly_wage", "currency",
    "controlling_minimum", "controlling_jurisdiction", "controlling_rule_version", "decision",
    "below_approved_minimum", "hourly_shortfall", "weekly_underpayment", "source_url",
    "evidence", "trace", "evaluated_at",
]

@router.get("/rules")
def rules():
    return cdb.get_rules()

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
    writer.writerows(row | {"trace": "; ".join(row["trace"])} for row in rows)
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
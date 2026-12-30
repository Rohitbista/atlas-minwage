"""Employee import, evaluation runs, re-evaluation and underpayment flags."""
import hashlib
import json
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from openpyxl import load_workbook

from atlas_minwage.database import compliance_db as cdb
from atlas_minwage.database import db
from atlas_minwage.services import engine

_lock = threading.RLock()

# Only what the decision needs: names, contacts, IDs and bank tokens are never stored.
FIELDS = {
    "employee_id": "employee_id", "work_country": "work_country", "work_state": "work_state",
    "pay_basis": "pay_basis", "hourly_rate": "hourly_rate_ast", "annual_salary": "annual_salary_ast",
    "weekly_hours": "scheduled_hours_per_week", "currency": "currency",
    "status": "employment_status", "coverage": "minimum_wage_coverage", "start_date": "start_date",
}

def default_dataset() -> Path:
    return db.DB_PATH.parent / "synthetic_employee_system_of_record.xlsx"

def today() -> date:
    return datetime.now(timezone.utc).date()

def _cell(field: str, value) -> str | None:
    if value is None or value == "":
        return None
    if field == "start_date":
        if isinstance(value, (int, float)):  # Excel serial date
            return (date(1899, 12, 30) + timedelta(days=int(value))).isoformat()
        return str(value)[:10]
    return str(value).strip()

def import_employees(path: Path | None = None) -> int:
    workbook = load_workbook(path or default_dataset(), read_only=True, data_only=True)
    rows = workbook.active.iter_rows(values_only=True)
    header = next(rows)
    records = []
    for row in rows:
        raw = dict(zip(header, row))
        if raw.get("employee_id"):
            records.append({k: _cell(k, raw.get(column)) for k, column in FIELDS.items()})
    workbook.close()
    with cdb.transaction() as conn:
        for record in records:
            conn.execute("DELETE FROM employees WHERE employee_id = ?", (record["employee_id"],))
            cdb.insert(conn, "employees", record)
    return len(records)

def _stale_sources(day: date) -> tuple:
    if day != today():
        return ()
    cutoff = f"{day.isoformat()}T00:00:00+00:00"  # rates change daily, at 00:00 UTC
    fresh = {r["source"] for r in cdb.query("SELECT * FROM source_health")
             if r["last_success_at"] and r["last_success_at"] >= cutoff}
    return tuple(s for s in ("federal", "bellwether") if s not in fresh)


def _update_flag(conn, result: dict, evaluation_id: int) -> None:
    """One open flag per employee. Only a clear COMPLIANT result for today closes it."""
    if result["evaluation_date"] != today().isoformat():
        return
    employee_id = result["employee_id"]
    if result["below_approved_minimum"]:
        conn.execute("INSERT OR IGNORE INTO flags (employee_id, opened_at, opened_evaluation_id) "
                     "VALUES (?, ?, ?)", (employee_id, cdb.now(), evaluation_id))
    elif result["decision"] == "COMPLIANT":
        conn.execute("UPDATE flags SET closed_at = ?, closed_evaluation_id = ? "
                     "WHERE employee_id = ? AND closed_at IS NULL",
                     (cdb.now(), evaluation_id, employee_id))

def run(day: date | None = None, trigger: str = "manual", jurisdiction: str | None = None) -> list[dict]:
    """Evaluate employees. A new history row is written only when the outcome changes."""
    day = day or today()
    with _lock:
        rules = cdb.get_rules()
        pending = cdb.get_proposals("REVIEW_REQUIRED")
        stale = _stale_sources(day)
        results = []
        # A past date is re-run with the pay data recorded for it, not with today's.
        recorded = {r["employee_id"]: r["inputs"] for r in latest_results(day)
                    if "inputs" in r} if day < today() else {}
        for employee in cdb.query("SELECT * FROM employees ORDER BY employee_id"):
            employee |= recorded.get(employee["employee_id"], {})
            if jurisdiction and jurisdiction not in engine.jurisdictions_for(employee):
                continue
            result = engine.evaluate(employee, rules, pending, day, stale)
            fingerprint = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
            with cdb.transaction() as conn:
                last = conn.execute(
                    "SELECT id, fingerprint, evaluated_at FROM evaluations WHERE employee_id = ? "
                    "AND evaluation_date = ? ORDER BY id DESC LIMIT 1",
                    (employee["employee_id"], day.isoformat())).fetchone()
                if last and last["fingerprint"] == fingerprint:
                    evaluation_id, at, = last["id"], last["evaluated_at"]
                else:
                    at = cdb.now()
                    evaluation_id = cdb.insert(conn, "evaluations", {
                        "employee_id": employee["employee_id"], "evaluation_date": day.isoformat(),
                        "decision": result["decision"], "fingerprint": fingerprint,
                        "trigger": trigger, "evaluated_at": at, "result": json.dumps(result)})
                _update_flag(conn, result, evaluation_id)
            results.append(result | {"evaluated_at": at})
        return results

def reevaluate_from(effective_date: str, trigger: str, jurisdiction: str) -> None:
    """Today, plus any earlier evaluated date that a retroactive change touches."""
    with _lock:
        days = {r["evaluation_date"] for r in cdb.query(
            "SELECT DISTINCT evaluation_date FROM evaluations WHERE evaluation_date >= ?",
            (effective_date,))} | {today().isoformat()}
        for day in sorted(days):
            run(date.fromisoformat(day), trigger, jurisdiction)

def reevaluate_due() -> list[int]:
    """Re-evaluate for approved rules that are now effective and not yet applied."""
    done = []
    with _lock:
        due = cdb.query(
            "SELECT * FROM active_rules WHERE effective_date <= ? AND id NOT IN "
            "(SELECT rule_id FROM rule_activations) ORDER BY id", (today().isoformat(),))
        for rule in due:
            reevaluate_from(rule["effective_date"], f"rule:{rule['id']}", rule["jurisdiction"])
            with cdb.transaction() as conn:
                cdb.insert(conn, "rule_activations", {"rule_id": rule["id"], "activated_at": cdb.now()})
            done.append(rule["id"])
    return done

def latest_results(day: date) -> list[dict]:
    rows = cdb.query(
        "SELECT result, evaluated_at, trigger FROM evaluations WHERE id IN "
        "(SELECT MAX(id) FROM evaluations WHERE evaluation_date = ? GROUP BY employee_id) "
        "ORDER BY employee_id", (day.isoformat(),))
    return [json.loads(r["result"]) | {"evaluated_at": r["evaluated_at"], "trigger": r["trigger"]}
            for r in rows]

def history(employee_id: str) -> list[dict]:
    rows = cdb.query("SELECT * FROM evaluations WHERE employee_id = ? ORDER BY id", (employee_id,))
    return [row | {"result": json.loads(row["result"])} for row in rows]
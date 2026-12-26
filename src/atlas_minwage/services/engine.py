"""Pure, deterministic compliance logic. No database, no network, no clock."""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, ROUND_UP

# Which approved rule sets apply to each work location.
JURISDICTIONS = {"Federal Territory": ["federal"], "Bellwether": ["federal", "bellwether"]}
WEEKS_PER_YEAR = 52
CENT = Decimal("0.01")

def jurisdictions_for(employee: dict) -> list[str]:
    if employee.get("work_country") != "Asteria":
        return []
    return JURISDICTIONS.get(employee.get("work_state"), [])

def rule_on(rules: list[dict], jurisdiction: str, day: str) -> dict | None:
    """Latest effective date wins; for the same date, the newest version (a correction) wins."""
    valid = [r for r in rules if r["jurisdiction"] == jurisdiction and r["effective_date"] <= day]
    return max(valid, key=lambda r: (r["effective_date"], r["version"]), default=None)

def _hourly_wage(employee: dict) -> Decimal | None:
    hours = Decimal(employee["weekly_hours"]) if employee.get("weekly_hours") else None
    if employee.get("pay_basis") == "Hourly" and employee.get("hourly_rate"):
        return Decimal(employee["hourly_rate"])
    if employee.get("pay_basis") == "Annual Salary" and employee.get("annual_salary") and hours and hours > 0:
        return Decimal(employee["annual_salary"]) / (hours * WEEKS_PER_YEAR)
    return None

def _money(value: Decimal, rounding=ROUND_HALF_UP) -> str:
    return str(value.quantize(CENT, rounding=rounding))

def evaluate(employee: dict, rules: list[dict], pending: list[dict], day: date,
             stale_sources: tuple = ()) -> dict:
    day_iso = day.isoformat()
    names = jurisdictions_for(employee)
    wage = _hourly_wage(employee)
    candidates = [r for name in names if (r := rule_on(rules, name, day_iso))]
    trace, missing, review = [], [], []

    if not names:
        missing.append("work location is missing or unsupported")
    if wage is None:
        missing.append("hourly wage cannot be determined from pay data")
    for name in names:
        current = rule_on(rules, name, day_iso)
        if current is None:
            missing.append(f"no approved {name} rule effective on {day_iso}")
        for p in pending:
            if p["source"] != name:
                continue
            if p["change_type"] in ("unparsed", "foreign_jurisdiction"):
                review.append(f"proposal {p['id']} from {name} could not be interpreted")
            elif (p["amount"] and p["effective_date"] <= day_iso
                  and (current is None or (p["effective_date"] >= current["effective_date"]
                                           and Decimal(p["amount"]) != Decimal(current["amount"])))):
                review.append(f"proposal {p['id']} ({name} {p['amount']} from "
                              f"{p['effective_date']}) is waiting for review")
        if name in stale_sources:
            review.append(f"{name} source has not been checked successfully in time")
    if employee.get("currency") != "AST":
        review.append("currency is not AST")
    if employee.get("coverage") != "Covered":
        review.append("coverage is not confirmed")
    if employee.get("status") != "Active":
        review.append("employee is not active")
    if employee.get("start_date") and employee["start_date"] > day_iso:
        review.append("employee had not started on the evaluation date")

    controlling = max(candidates, key=lambda r: Decimal(r["amount"]), default=None)
    shortfall = None
    below = False
    if wage is not None and controlling and employee.get("currency") == "AST":
        gap = Decimal(controlling["amount"]) - wage
        below = gap > 0
        # Shortfalls round up, so a real underpayment never shows as 0.00.
        shortfall = gap if below else None
        trace.append(f"wage {_money(wage)} vs highest approved minimum {controlling['amount']} "
                     f"({controlling['jurisdiction']} v{controlling['version']}); equal counts as compliant")

    if missing:
        decision = "INSUFFICIENT_DATA"
    elif review:
        decision = "REVIEW_REQUIRED"
    else:
        decision = "NON_COMPLIANT" if below else "COMPLIANT"
    trace += missing + review
    if below and decision != "NON_COMPLIANT":
        trace.append("below the approved minimum: shortfall shown is provisional")

    hours = employee.get("weekly_hours")
    return {
        "employee_id": employee["employee_id"],
        "evaluation_date": day_iso,
        "work_jurisdiction": employee.get("work_state"),
        "actual_hourly_wage": _money(wage) if wage is not None else None,
        "currency": employee.get("currency"),
        "candidate_rules": candidates,
        "controlling_minimum": controlling and controlling["amount"],
        "controlling_jurisdiction": controlling and controlling["jurisdiction"],
        "controlling_rule_version": controlling and controlling["version"],
        "decision": decision,
        "below_approved_minimum": below,
        "hourly_shortfall": _money(shortfall, ROUND_UP) if shortfall else None,
        "weekly_underpayment": _money(shortfall * Decimal(hours), ROUND_UP) if shortfall and hours else None,
        "source_url": controlling and controlling["source_url"],
        "evidence": controlling and controlling["evidence"],
        "trace": trace,
    }
"""Fake government pages and short-cuts. Rates are invented, and dates are relative to today."""
import html
from datetime import timedelta

import httpx

from atlas_minwage.database import compliance_db as cdb
from atlas_minwage.services import evaluation, monitor, review


def day(offset: int = 0):
    return evaluation.today() + timedelta(days=offset)


def long_date(value) -> str:
    return f"{value:%B} {value.day}, {value.year}"  # works on Windows and Linux


def notice(kind, notice_id, summary, status="Published", title="A notice"):
    return [kind, long_date(day(-30)), notice_id, title, summary, status,
            "Read notice", "Jurisdiction", "Asteria", "Publication status", status]


def rate_sentence(amount, effective) -> str:
    return f"The rate will be {amount} AST per hour effective {long_date(effective)}."


QUIET = {
    "federal": [notice("News release", "AFWA-2026-0001", "Office hours changed.", "Informational only")],
    "bellwether": [notice("News release", "BDL-2026-0001", "New claim portal.", "Informational only")],
}


class Sites:
    """Stands in for both websites. Change them with publish()."""

    def __init__(self):
        self.pages = {}
        self.publish("federal", "12.00")
        self.publish("bellwether", "15.00")

    def publish(self, source, amount, effective=None, notices=(), extra_markup=""):
        lines = ["Last updated", long_date(day()), "Current general rate", amount, "AST per hour",
                 "Effective", long_date(effective or day()), "Rule ID", f"{source}-MW",
                 "Source version", "1"]
        for item in [*notices, *QUIET[source]]:
            lines += item
        body = "".join(f"<div>{html.escape(line)}</div>" for line in lines)
        self.pages[source] = f"<html><body>{extra_markup}{body}</body></html>"

    def break_page(self, source):
        self.pages[source] = "<html><body>Service unavailable</body></html>"

    def fetch(self, url):
        source = next(name for name, address in monitor.SOURCES.items() if address == url)
        page = self.pages[source]
        if isinstance(page, Exception):
            raise page
        return page

    def take_down(self, source):
        self.pages[source] = httpx.ConnectError("site is down")


def add_employee(employee_id="E1", rate="13.00", state="Federal Territory", **changes):
    record = {"employee_id": employee_id, "work_country": "Asteria", "work_state": state,
              "pay_basis": "Hourly", "hourly_rate": rate, "annual_salary": None, "weekly_hours": "40",
              "currency": "AST", "status": "Active", "coverage": "Covered", "start_date": "2020-01-01"}
    with cdb.transaction() as conn:
        cdb.insert(conn, "employees", record | changes)


def set_pay(employee_id, rate):
    with cdb.transaction() as conn:
        conn.execute("UPDATE employees SET hourly_rate = ? WHERE employee_id = ?", (rate, employee_id))


def waiting(**match):
    return [p for p in cdb.get_proposals("REVIEW_REQUIRED")
            if all(p[key] == value for key, value in match.items())]


def approve(amount, source="federal", note="checked"):
    proposal = waiting(amount=amount, source=source)[0]
    return review.decide(proposal["id"], True, "tester", note)


def baseline():
    """First check of both sites, then approval of both current rates (12.00 and 15.00)."""
    monitor.check_all_sources()
    approve("12.00")
    approve("15.00", "bellwether")


def result(employee_id="E1", on=None):
    return next(r for r in evaluation.latest_results(on or day()) if r["employee_id"] == employee_id)


def open_flags():
    return cdb.query("SELECT * FROM flags WHERE closed_at IS NULL")

"""HTTP interface, and the supplied dataset when it is present in data/."""
import csv
import io
import math
from fractions import Fraction

import pytest
from fastapi.testclient import TestClient

from atlas_minwage.app.server import app
from atlas_minwage.database import compliance_db as cdb
from atlas_minwage.services import evaluation, monitor

from conftest import ROOT
from helpers import add_employee, baseline, waiting

DATASET = ROOT / "data" / "synthetic_employee_system_of_record.xlsx"
client = TestClient(app)  # without "with", so the scheduler does not start


def test_review_evidence_and_export(sites):
    add_employee(rate="11.00")
    monitor.check_all_sources()
    proposal = waiting(amount="12.00")[0]["id"]
    detail = client.get(f"/api/v1/proposals/{proposal}").json()
    assert detail["evidence"] and detail["source_url"] and "diff" in detail
    url = f"/api/v1/proposals/{proposal}/approve"
    assert client.post(url, json={"reviewer": "a"}).status_code == 200
    assert client.post(url, json={"reviewer": "a"}).status_code == 409
    rows = list(csv.DictReader(io.StringIO(client.get("/api/v1/evaluations?format=csv").text)))
    assert "federal v1 12.00" in rows[0]["candidate_rules"]
    assert "hourly_rate=11.00" in rows[0]["inputs"]
    assert client.get("/api/v1/flags").json()[0]["employee_id"] == "E1"


def test_withdrawal_needs_a_note(sites):
    baseline()
    rule_id = cdb.get_rules()[0]["id"]
    url = f"/api/v1/rules/{rule_id}/withdraw"
    assert client.post(url, json={"reviewer": "a"}).status_code == 422
    assert client.post(url, json={"reviewer": "a", "note": "error"}).status_code == 200


@pytest.mark.skipif(not DATASET.exists(), reason="dataset not found in data/")
def test_supplied_dataset_matches_an_independent_calculation(sites):
    assert evaluation.import_employees(DATASET) > 30
    baseline()
    results = evaluation.latest_results(evaluation.today())
    assert len(results) > 30
    checked = 0
    for row in results:
        if row["decision"] not in ("COMPLIANT", "NON_COMPLIANT"):
            continue
        pay = row["inputs"]
        minimum = Fraction("15.00" if pay["work_state"] == "Bellwether" else "12.00")
        if pay["pay_basis"] == "Hourly":
            wage = Fraction(pay["hourly_rate"])
        else:
            wage = Fraction(pay["annual_salary"]) / (Fraction(pay["weekly_hours"]) * 52)
        assert (row["decision"] == "NON_COMPLIANT") == (wage < minimum)
        if wage < minimum:
            cents = math.ceil((minimum - wage) * 100)
            assert Fraction(row["hourly_shortfall"]) * 100 == cents
        checked += 1
    assert checked > 0

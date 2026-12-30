"""The calculation itself: no database, no network."""
from datetime import date

import pytest

from atlas_minwage.services import engine

ON = date(2030, 6, 1)


def rule(jurisdiction, amount, effective="2030-01-01", version=1):
    return {"jurisdiction": jurisdiction, "amount": amount, "effective_date": effective,
            "version": version, "source_url": "u", "evidence": "e"}


RULES = [rule("federal", "12.00"), rule("bellwether", "15.00")]


def employee(**changes):
    return {"employee_id": "E1", "work_country": "Asteria", "work_state": "Federal Territory",
            "pay_basis": "Hourly", "hourly_rate": "13.00", "annual_salary": None, "weekly_hours": "40",
            "currency": "AST", "status": "Active", "coverage": "Covered",
            "start_date": "2020-01-01"} | changes


def evaluate(rules=RULES, pending=(), stale=(), **changes):
    return engine.evaluate(employee(**changes), rules, list(pending), ON, stale)


@pytest.mark.parametrize("wage, decision", [
    ("11.99", "NON_COMPLIANT"), ("12.00", "COMPLIANT"), ("12.01", "COMPLIANT")])
def test_threshold(wage, decision):
    assert evaluate(hourly_rate=wage)["decision"] == decision


def test_shortfall_and_weekly_underpayment():
    outcome = evaluate(hourly_rate="10.50")
    assert (outcome["hourly_shortfall"], outcome["weekly_underpayment"]) == ("1.50", "60.00")


def test_salaried_rounding_never_shows_underpaid_wage_as_the_minimum():
    # 24959 / (40 * 52) = 11.999519...
    outcome = evaluate(pay_basis="Annual Salary", hourly_rate=None, annual_salary="24959")
    assert outcome["decision"] == "NON_COMPLIANT"
    assert (outcome["actual_hourly_wage"], outcome["hourly_shortfall"]) == ("11.99", "0.01")


def test_salary_exactly_at_the_minimum_is_compliant():
    outcome = evaluate(pay_basis="Annual Salary", hourly_rate=None, annual_salary="24960")
    assert outcome["decision"] == "COMPLIANT"


@pytest.mark.parametrize("federal, state, controlling", [
    ("12.00", "15.00", "bellwether"), ("16.00", "15.00", "federal")])
def test_higher_rate_controls_in_bellwether(federal, state, controlling):
    rules = [rule("federal", federal), rule("bellwether", state)]
    outcome = evaluate(rules, work_state="Bellwether")
    assert outcome["controlling_jurisdiction"] == controlling
    assert len(outcome["candidate_rules"]) == 2


def test_state_rate_does_not_apply_outside_bellwether():
    assert evaluate()["controlling_minimum"] == "12.00"


@pytest.mark.parametrize("effective, expected", [
    ("2030-05-31", "14.00"), ("2030-06-01", "14.00"), ("2030-06-02", "12.00")])
def test_effective_date(effective, expected):
    rules = [rule("federal", "12.00"), rule("federal", "14.00", effective, 2)]
    assert evaluate(rules)["controlling_minimum"] == expected


def test_correction_for_the_same_date_wins():
    rules = [rule("federal", "12.00"), rule("federal", "12.50", version=2)]
    assert evaluate(rules)["controlling_rule_version"] == 2


@pytest.mark.parametrize("changes", [
    {"hourly_rate": None}, {"hourly_rate": "N/A"}, {"hourly_rate": "NaN"},
    {"hourly_rate": "Infinity"}, {"hourly_rate": "-5"}, {"hourly_rate": "0"},
    {"pay_basis": "Commission"}, {"work_state": "Elsewhere"}, {"work_country": None},
    {"pay_basis": "Annual Salary", "annual_salary": "30000", "weekly_hours": None}])
def test_missing_or_invalid_data(changes):
    assert evaluate(**changes)["decision"] == "INSUFFICIENT_DATA"


def test_missing_rule_is_not_a_pass():
    outcome = evaluate([rule("federal", "12.00")], work_state="Bellwether", hourly_rate="50")
    assert outcome["decision"] == "INSUFFICIENT_DATA"


@pytest.mark.parametrize("changes", [
    {"currency": "USD"}, {"coverage": "Exempt"}, {"status": "Terminated"},
    {"start_date": "2030-07-01"}])
def test_uncertain_cases_go_to_review(changes):
    assert evaluate(**changes)["decision"] == "REVIEW_REQUIRED"


def test_stale_source_blocks_a_pass():
    assert evaluate(stale=("federal",))["decision"] == "REVIEW_REQUIRED"


def test_pending_change_blocks_a_pass_from_its_effective_date():
    pending = {"id": 1, "source": "federal", "change_type": "rate_change",
               "amount": "14.00", "effective_date": "2030-06-01"}
    assert evaluate(pending=[pending])["decision"] == "REVIEW_REQUIRED"
    later = pending | {"effective_date": "2030-07-01"}
    assert evaluate(pending=[later])["decision"] == "COMPLIANT"


def test_same_inputs_give_the_same_result_and_are_recorded():
    assert evaluate() == evaluate()
    assert evaluate()["inputs"]["weekly_hours"] == "40"

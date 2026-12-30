"""Approval, versioning, re-evaluation, flags and history."""
import sqlite3

import pytest

from atlas_minwage.database import compliance_db as cdb
from atlas_minwage.services import evaluation, monitor, review

from helpers import (add_employee, approve, baseline, day, notice, open_flags, rate_sentence,
                     result, set_pay, waiting)


def publish_future(sites, amount="14.00", offset=30):
    sites.publish("federal", "12.00",
                  notices=[notice("Final notice", "AFWA-2026-0020", rate_sentence(amount, day(offset)))])
    monitor.check_all_sources()


def test_full_loop_from_change_to_flag(sites):
    add_employee(rate="12.20")
    baseline()
    assert result()["decision"] == "COMPLIANT"
    sites.publish("federal", "12.50")
    monitor.check_all_sources()
    assert result()["decision"] == "REVIEW_REQUIRED" and not open_flags()
    approve("12.50", note="new daily rate")
    assert (result()["decision"], result()["hourly_shortfall"]) == ("NON_COMPLIANT", "0.30")
    assert len(open_flags()) == 1
    assert [h["decision"] for h in evaluation.history("E1")][-1] == "NON_COMPLIANT"


def test_one_open_flag_that_closes_and_keeps_history(sites):
    add_employee(rate="11.00")
    baseline()
    evaluation.run()
    monitor.check_all_sources()
    assert len(open_flags()) == 1
    set_pay("E1", "13.00")
    evaluation.run()
    assert not open_flags()
    assert len(cdb.query("SELECT * FROM flags")) == 1
    assert {h["decision"] for h in evaluation.history("E1")} >= {"NON_COMPLIANT", "COMPLIANT"}


def test_only_affected_employees_are_re_evaluated(sites):
    add_employee("FED")
    add_employee("BW", state="Bellwether", rate="16.00")
    baseline()
    sites.publish("bellwether", "17.00")
    monitor.check_all_sources()
    before = len(evaluation.history("FED"))
    approve("17.00", "bellwether")
    assert result("BW")["decision"] == "NON_COMPLIANT"
    assert len(evaluation.history("FED")) == before


def test_future_rule_activates_once_on_its_date(sites, monkeypatch):
    add_employee(rate="13.00")
    baseline()
    publish_future(sites)
    rule_id = approve("14.00")["rule_id"]
    assert result()["decision"] == "COMPLIANT"
    effective = day(30)
    monkeypatch.setattr(evaluation, "today", lambda: effective)
    with cdb.transaction() as conn:  # the monitor checks the sources before it re-evaluates
        conn.execute("UPDATE source_health SET last_success_at = ?", (f"{effective}T00:05:00+00:00",))
    assert evaluation.reevaluate_due() == [rule_id]
    assert result(on=effective)["decision"] == "NON_COMPLIANT"
    assert evaluation.reevaluate_due() == []


def test_rejected_proposal_creates_no_rule(sites):
    add_employee()
    baseline()
    publish_future(sites)
    review.decide(waiting(amount="14.00")[0]["id"], False, "tester", "wrong")
    assert len(cdb.get_rules()) == 2
    assert result()["decision"] == "COMPLIANT"


def test_a_proposal_is_decided_only_once(sites):
    monitor.check_all_sources()
    proposal = waiting(amount="12.00")[0]["id"]
    review.decide(proposal, True, "first")
    with pytest.raises(review.NotReviewable):
        review.decide(proposal, False, "second")
    assert [d["reviewer"] for d in cdb.get_proposal(proposal)["decisions"]] == ["first"]


def test_replacing_a_rate_for_the_same_date_needs_a_note(sites):
    baseline()
    sites.publish("federal", "12.50")
    monitor.check_all_sources()
    with pytest.raises(review.NotReviewable):
        approve("12.50", note=None)
    assert waiting(amount="12.50")  # still waiting: the status change was rolled back
    approve("12.50", note="same-day correction")
    versions = [(r["version"], r["amount"]) for r in cdb.get_rules() if r["jurisdiction"] == "federal"]
    assert versions == [(1, "12.00"), (2, "12.50")]


def test_rules_cannot_be_edited_or_deleted(sites):
    baseline()
    for statement in ("UPDATE rules SET amount = '1.00'", "DELETE FROM rules"):
        with pytest.raises(sqlite3.IntegrityError), cdb.transaction() as conn:
            conn.execute(statement)


def test_retroactive_change_uses_the_pay_recorded_for_that_date(sites):
    add_employee(rate="12.20")
    sites.publish("federal", "12.00", effective=day(-10))
    baseline()
    evaluation.run(day(-1))
    set_pay("E1", "20.00")
    sites.publish("federal", "12.00", effective=day(-10), notices=[
        notice("Correction", "AFWA-2026-0021", rate_sentence("12.50", day(-5)))])
    monitor.check_all_sources()
    approve("12.50")
    past = result(on=day(-1))
    assert (past["actual_hourly_wage"], past["decision"]) == ("12.20", "NON_COMPLIANT")
    assert result()["actual_hourly_wage"] == "20.00"


def test_withdrawn_rule_is_kept_but_no_longer_used(sites):
    add_employee(rate="12.20")
    baseline()
    sites.publish("federal", "12.50")
    monitor.check_all_sources()
    rule_id = approve("12.50")["rule_id"]
    review.withdraw(rule_id, "tester", "approved in error")
    assert result()["decision"] == "COMPLIANT"
    assert rule_id not in [r["id"] for r in cdb.get_rules()]
    assert next(r for r in cdb.get_registry() if r["id"] == rule_id)["withdrawn_at"]
    with pytest.raises(review.NotReviewable):
        review.withdraw(rule_id, "tester", "again")

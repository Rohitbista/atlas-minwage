"""Groq may raise caution or suggest values. It may not approve or release anything."""
import json

import httpx
import pytest

from atlas_minwage.database import compliance_db as cdb
from atlas_minwage.services import llm, monitor

from helpers import add_employee, baseline, day, notice, result, waiting


class Groq:
    def __init__(self):
        self.calls = 0
        self.answer = {"affects_wage_rule": False, "amount": None, "effective_date": None}

    def post(self, url, **kwargs):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        body = {"choices": [{"message": {"content": json.dumps(self.answer)}}]}
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))


@pytest.fixture
def groq(monkeypatch):
    fake = Groq()
    monkeypatch.setattr(llm, "GROQ_API_KEY", "test-key")
    monkeypatch.setattr(llm, "LLM_MODEL", "test-model")
    monkeypatch.setattr(llm.httpx, "post", fake.post)
    return fake


def set_aside():
    return [p for p in cdb.get_proposals() if p["llm"]]


def test_agreement_changes_nothing_and_is_recorded(sites, groq):
    add_employee()
    baseline()
    assert groq.calls == 2  # one unrelated notice on each site
    assert {p["status"] for p in set_aside()} == {"DISCOVERED"}
    assert result()["decision"] == "COMPLIANT"


def test_same_notice_is_not_sent_again(sites, groq):
    baseline()
    sites.publish("federal", "12.50")
    monitor.check_all_sources()
    assert groq.calls == 2


def test_escalation_holds_but_does_not_create_a_rule(sites, groq):
    add_employee()
    groq.answer = {"affects_wage_rule": True, "amount": "99.99", "effective_date": str(day())}
    baseline()
    escalated = waiting(change_type="llm_escalation")
    assert len(escalated) == 2
    assert all(p["amount"] is None for p in escalated)  # 99.99 is not written in the notice
    assert len(cdb.get_rules()) == 2
    assert result()["decision"] == "REVIEW_REQUIRED"


@pytest.mark.parametrize("answer", [httpx.ConnectError("rate limited"), {"affects_wage_rule": "yes"}])
def test_failed_check_asks_a_person_without_holding_results(sites, groq, answer):
    add_employee()
    groq.answer = answer
    baseline()
    assert all("LLM_CHECK_FAILED" in p["flags"] for p in set_aside())
    assert {p["status"] for p in set_aside()} == {"REVIEW_REQUIRED"}
    assert result()["decision"] == "COMPLIANT"


def test_suggested_values_still_need_approval(sites, groq):
    add_employee()
    baseline()
    effective = day(30)
    groq.answer = {"affects_wage_rule": True, "amount": "14.00", "effective_date": str(effective)}
    text = f"Pay becomes 14.00 AST hourly from {effective:%B} {effective.day}, {effective.year}."
    sites.publish("federal", "12.00", notices=[notice("Wage order", "AFWA-2026-0030", text)])
    monitor.check_all_sources()
    proposal = waiting(amount="14.00")[0]
    assert "LLM_EXTRACTED" in proposal["flags"]
    assert len(cdb.get_rules()) == 2
    assert result()["decision"] == "REVIEW_REQUIRED"  # the unparsed hold stays


def test_without_a_key_nothing_is_sent(sites):
    baseline()  # the autouse fixture fails the test if anything reaches the network
    assert set_aside() == []

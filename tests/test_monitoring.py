"""Change detection, classification, failures and proposal state."""
import pytest

from atlas_minwage.database import compliance_db as cdb
from atlas_minwage.services import evaluation, monitor, review, snapshots

from helpers import (QUIET, add_employee, approve, baseline, day, notice, rate_sentence, result,
                     waiting)


def snapshot_count():
    return len(cdb.query("SELECT id FROM snapshots"))


def test_first_check_proposes_but_never_approves(sites):
    add_employee()
    assert [r["status"] for r in monitor.check_all_sources()] == ["baseline", "baseline"]
    assert cdb.get_rules() == []
    assert {p["amount"] for p in waiting()} == {"12.00", "15.00"}
    assert waiting()[0]["published_date"] == day().isoformat()
    assert result()["decision"] == "INSUFFICIENT_DATA"


def test_repeating_a_check_adds_nothing(sites):
    add_employee()
    baseline()
    counts = lambda: (snapshot_count(), len(cdb.get_proposals()), len(evaluation.history("E1")))
    before = counts()
    monitor.check_all_sources()
    monitor.check_all_sources()
    assert counts() == before


def test_markup_only_change_is_ignored(sites):
    monitor.check_all_sources()
    sites.publish("federal", "12.00", extra_markup="<script>var build = 2</script>")
    assert monitor.check_all_sources()[0]["status"] == "unchanged"


def test_change_is_detected_with_a_diff(sites):
    baseline()
    sites.publish("federal", "12.50")
    outcome = monitor.check_all_sources()[0]
    assert outcome["status"] == "changed"
    assert "-12.00" in outcome["diff"] and "+12.50" in outcome["diff"]
    stored = snapshots.get_diff(waiting(amount="12.50")[0]["snapshot_id"])
    assert stored["diff"] == outcome["diff"]


@pytest.mark.parametrize("item, change_type", [
    (notice("Proposed rule", "AFWA-2026-0002", rate_sentence("20.00", day(30)),
            "Comment period open"), "proposed_not_law"),
    (notice("News release", "AFWA-2026-0003", "A new portal.", "Informational only"), "irrelevant"),
    (notice("Correction", "AFWA-2026-0004", "A table is fixed. The wage rate is unchanged."),
     "non_rate_correction")])
def test_content_that_is_not_a_new_rule(sites, item, change_type):
    sites.publish("federal", "12.00", notices=[item])
    monitor.check_all_sources()
    proposal = next(p for p in cdb.get_proposals() if p["item_key"] == item[2])
    assert (proposal["status"], proposal["change_type"], proposal["amount"]) == (
        "DISCOVERED", change_type, None)


@pytest.mark.parametrize("item", [
    notice("Correction", "AFWA-2026-0005",
           f"The effective date is now {day(60):%B} 1, {day(60).year}. The wage rate is unchanged."),
    notice("Emergency order", "AFWA-2026-0006", "Pay rises soon."),
    notice("Final notice", "BDL-2026-0007", rate_sentence("20.00", day(30)))])
def test_unclear_content_goes_to_a_person(sites, item):
    sites.publish("federal", "12.00", notices=[item])
    monitor.check_all_sources()
    assert next(p for p in cdb.get_proposals() if p["item_key"] == item[2])["status"] == "REVIEW_REQUIRED"


def test_future_effective_notice_is_extracted_and_labelled(sites):
    sites.publish("federal", "12.00",
                  notices=[notice("Final notice", "AFWA-2026-0008", rate_sentence("14.00", day(30)))])
    monitor.check_all_sources()
    proposal = waiting(amount="14.00")[0]
    assert proposal["effective_date"] == day(30).isoformat()
    assert "FUTURE_EFFECTIVE" in proposal["flags"]


@pytest.mark.parametrize("position", ["before other notices", "last on the page"])
def test_unknown_status_is_not_misread(sites, monkeypatch, position):
    add_employee()
    baseline()
    withdrawn = notice("Final notice", "AFWA-2026-0009", "The increase is withdrawn.", "Withdrawn")
    if position == "last on the page":
        monkeypatch.setitem(QUIET, "federal", [*QUIET["federal"], withdrawn])
        sites.publish("federal", "12.00")
    else:
        sites.publish("federal", "12.00", notices=[withdrawn])
    monitor.check_all_sources()
    assert waiting(change_type="unparsed")
    assert result()["decision"] == "REVIEW_REQUIRED"


@pytest.mark.parametrize("failure", ["break_page", "take_down"])
def test_failed_fetch_keeps_the_last_good_snapshot(sites, failure):
    baseline()
    before = snapshot_count()
    getattr(sites, failure)("federal")
    assert monitor.check_all_sources()[0]["status"] == "failed"
    assert snapshot_count() == before
    health = cdb.query("SELECT * FROM source_health WHERE source = 'federal'")[0]
    assert health["consecutive_failures"] == 1 and health["last_error"]


def test_no_successful_check_today_blocks_a_pass(sites):
    add_employee()
    baseline()
    with cdb.transaction() as conn:
        conn.execute("UPDATE source_health SET last_success_at = ? WHERE source = 'federal'",
                     (f"{day(-1)}T23:59:00+00:00",))
    evaluation.run()
    assert result()["decision"] == "REVIEW_REQUIRED"


def test_newer_publication_supersedes_the_waiting_proposal(sites):
    item = lambda amount: notice("Final notice", "AFWA-2026-0010", rate_sentence(amount, day(30)))
    sites.publish("federal", "12.00", notices=[item("14.00")])
    monitor.check_all_sources()
    old = waiting(amount="14.00")[0]["id"]
    sites.publish("federal", "12.00", notices=[item("14.50")])
    monitor.check_all_sources()
    assert cdb.get_proposal(old)["status"] == "SUPERSEDED"
    with pytest.raises(review.NotReviewable):
        review.decide(old, True, "tester")


def test_return_to_an_earlier_value_is_not_treated_as_a_duplicate(sites):
    baseline()
    sites.publish("federal", "12.50")
    monitor.check_all_sources()
    approve("12.50")
    sites.publish("federal", "12.00")
    monitor.check_all_sources()
    proposal = waiting(amount="12.00")[0]
    assert "CONFLICTS_WITH_APPROVED_RULE" in proposal["flags"]

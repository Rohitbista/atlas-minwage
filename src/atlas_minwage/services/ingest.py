"""Turn saved snapshots into proposals. Rules decide first; an LLM gives a second opinion on
the unclear cases. Nothing is auto-approved."""
import hashlib
import json
import logging
import re
from datetime import date, datetime, timezone
from decimal import Decimal

from atlas_minwage.config.settings import LLM_MODEL
from atlas_minwage.database import compliance_db as cdb
from atlas_minwage.services import llm
from atlas_minwage.services.parser import parse_page

logger = logging.getLogger("uvicorn.error")

# A source is authoritative only for its own jurisdiction and notice prefix.
NOTICE_PREFIX = {"federal": "AFWA-", "bellwether": "BDL-"}
RATE_SENTENCE = re.compile(
    r"(\d+\.\d{2}) AST per hour effective ([A-Z][a-z]+ \d{1,2}, \d{4})"
)
# Every date and decimal figure a notice mentions, to spot notices that give more than one.
ANY_DATE = re.compile(r"[A-Z][a-z]+ \d{1,2}, \d{4}")
ANY_AMOUNT = re.compile(r"(?<![\d.])\d+\.\d{2}(?!\.?\d)")
# A "rate is unchanged" correction that mentions any of these still needs a person.
DATE_OR_RATE = re.compile(r"[A-Z][a-z]+ \d{1,2}, \d{4}|effective|\d+\.\d{2}\s*AST", re.IGNORECASE)


def classify(source: str, notice: dict) -> dict:
    """Decide what a notice is. Anything not clearly understood goes to a person."""
    kind, status = notice["type"].lower(), notice["status"]
    result = {"amount": None, "effective_date": None}

    def done(change_type, proposal_status):
        return result | {"change_type": change_type, "status": proposal_status}

    if not notice["notice_id"].startswith(NOTICE_PREFIX[source]):
        return done("foreign_jurisdiction", "REVIEW_REQUIRED")
    if "proposed" in kind or status == "Comment period open":
        return done("proposed_not_law", "DISCOVERED")
    if status == "Informational only":
        return done("irrelevant", "DISCOVERED")
    if ("correction" in kind and "wage rate is unchanged" in notice["summary"].lower()
            and not DATE_OR_RATE.search(notice["summary"])):
        return done("non_rate_correction", "DISCOVERED")
    if "interpretive" in kind or "ruling" in kind:
        return done("interpretation", "REVIEW_REQUIRED")

    summary = notice["summary"]
    rates = RATE_SENTENCE.findall(summary)
    # A second rate or date (an old value, a phase-in) makes it unclear which one applies.
    single = (len(rates) == 1 and len(set(ANY_DATE.findall(summary))) == 1
              and len(set(ANY_AMOUNT.findall(summary))) == 1)
    if ("final" in kind or "correction" in kind) and single:
        amount, effective = rates[0]
        try:
            result["effective_date"] = datetime.strptime(effective, "%B %d, %Y").date().isoformat()
        except ValueError:
            return done("unparsed", "REVIEW_REQUIRED")
        result["amount"] = amount
        return done("rate_change", "REVIEW_REQUIRED")
    return done("unparsed", "REVIEW_REQUIRED")


def _candidates(source: str, page: dict):
    card = page["rate_card"]
    evidence = (f"Rate card: {card['amount']} {card['currency']} per {card['unit']}, effective "
                f"{card['effective_date']}, rule {card['rule_id']}, "
                f"source version {card['source_version']}")
    yield {
        "origin": "rate_card",
        "item_key": f"{card['rule_id']}@{card['effective_date']}",
        "identity": [card["amount"], card["effective_date"]],
        "change_type": "rate_change", "status": "REVIEW_REQUIRED",
        "amount": card["amount"], "effective_date": card["effective_date"],
        "published_date": page["rate_card"].get("published_date"), "evidence": evidence,
    }
    for notice in page["notices"]:
        yield {
            "origin": "notice",
            "item_key": notice["notice_id"],
            "identity": [notice[k] for k in ("type", "published_date", "title", "summary", "status")],
            "published_date": notice["published_date"],
            "evidence": f"{notice['notice_id']} | {notice['type']} | {notice['title']}: {notice['summary']}",
            **classify(source, notice),
        }


def _previous(conn, source: str, item: dict):
    return conn.execute(
        "SELECT fingerprint FROM proposals WHERE source = ? AND origin = ? AND item_key = ? "
        "ORDER BY id DESC LIMIT 1", (source, item["origin"], item["item_key"])).fetchone()


def _is_new(source: str, item: dict) -> bool:
    with cdb.transaction() as conn:
        previous = _previous(conn, source, item)
    return not previous or previous["fingerprint"] != item["fingerprint"]


def _second_opinion(item: dict) -> None:
    """The LLM can send an item to review or suggest values. It can never lower a warning."""
    unparsed = item["change_type"] == "unparsed"
    set_aside = item["change_type"] in ("non_rate_correction", "irrelevant")
    if not (unparsed or set_aside) or not llm.enabled():
        return
    try:
        answer = llm.read_notice(item["evidence"])
    except llm.LLMError as error:
        logger.warning("LLM check failed for %s: %s", item["item_key"], error)
        # A person looks at it. A set-aside item does not hold any evaluation.
        item["status"] = "REVIEW_REQUIRED"
        item["flags"] = ["LLM_CHECK_FAILED"]
        item["llm"] = json.dumps({"model": LLM_MODEL, "error": str(error)})
        return
    item["llm"] = json.dumps(answer)
    if set_aside:
        if not answer["affects_wage_rule"]:
            return
        item["status"], item["change_type"] = "REVIEW_REQUIRED", "llm_escalation"
    if answer["amount"]:
        item["amount"], item["effective_date"] = answer["amount"], answer["effective_date"]
        item["flags"] = ["LLM_EXTRACTED"]


def _save(conn, snapshot: dict, item: dict) -> bool:
    source = snapshot["source"]
    previous = _previous(conn, source, item)
    if previous and previous["fingerprint"] == item["fingerprint"]:
        return False  # same publication seen again

    flags = item.pop("flags", [])
    if previous:
        flags.append("REVISES_EARLIER_PUBLICATION")
        # The source has replaced its earlier text, so the older proposal can no longer be approved.
        waiting = conn.execute(
            "SELECT id FROM proposals WHERE source = ? AND origin = ? AND item_key = ? "
            "AND status = 'REVIEW_REQUIRED'", (source, item["origin"], item["item_key"])).fetchall()
        for old in waiting:
            conn.execute("UPDATE proposals SET status = 'SUPERSEDED' WHERE id = ?", (old["id"],))
            cdb.insert(conn, "decisions", {
                "proposal_id": old["id"], "action": "SUPERSEDED", "reviewer": "system",
                "note": "the source published a newer version", "decided_at": cdb.now()})

    amount, effective = item["amount"], item["effective_date"]
    if amount:
        today = datetime.now(timezone.utc).date().isoformat()
        current = conn.execute(
            "SELECT amount FROM active_rules WHERE jurisdiction = ? AND effective_date = ? "
            "ORDER BY version DESC LIMIT 1", (source, effective)).fetchone()
        # Only the latest version counts: a return to an older value is a real change.
        if (current and Decimal(current["amount"]) == Decimal(amount)
                and "LLM_EXTRACTED" not in flags):
            item["status"], item["change_type"] = "DISCOVERED", "duplicate_of_approved_rule"
        if effective > today:
            flags.append("FUTURE_EFFECTIVE")
        elif effective < today:
            flags.append("RETROACTIVE")

    cdb.insert(conn, "proposals", item | {
        "source": source, "currency": "AST" if amount else None,
        "unit": "hour" if amount else None, "source_url": snapshot["url"],
        "flags": json.dumps(flags), "snapshot_id": snapshot["id"], "created_at": cdb.now(),
    })
    return True


def process_pending() -> int:
    """Safe to repeat. Also catches up on snapshots left over after a crash or restart."""
    created = 0
    for snapshot in cdb.pending_snapshots():
        error = None
        try:
            items = list(_candidates(snapshot["source"], parse_page(snapshot["text"])))
        except (ValueError, KeyError) as exc:
            error = str(exc)
            logger.error("[%s] snapshot %s needs review: %s", snapshot["source"], snapshot["id"], error)
            items = [{
                "origin": "parser", "item_key": f"snapshot-{snapshot['id']}", "identity": [error],
                "change_type": "unparsed", "status": "REVIEW_REQUIRED", "amount": None,
                "effective_date": None, "published_date": None,
                "evidence": f"Extraction failed: {error}",
            }]
        for item in items:
            item["fingerprint"] = hashlib.sha256(
                json.dumps(item.pop("identity")).encode()).hexdigest()
        # Only new or changed items go on, so the LLM is not asked about the same notice daily.
        items = [item for item in items if _is_new(snapshot["source"], item)]
        for item in items:
            if item["origin"] == "notice":
                _second_opinion(item)  # outside the transaction: it is a network call
        with cdb.transaction() as conn:
            created += sum(_save(conn, snapshot, item) for item in items)
            cdb.insert(conn, "processed_snapshots", {
                "snapshot_id": snapshot["id"], "processed_at": cdb.now(), "error": error})
    return created
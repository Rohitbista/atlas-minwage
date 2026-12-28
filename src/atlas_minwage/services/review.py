"""Human approval, rejection and withdrawal."""
from decimal import Decimal

from atlas_minwage.database import compliance_db as cdb
from atlas_minwage.services import evaluation

class NotReviewable(Exception):
    pass

def decide(proposal_id: int, approve: bool, reviewer: str, note: str | None = None) -> dict:
    status = "APPROVED" if approve else "REJECTED"
    with cdb.transaction() as conn:
        # Conditional update, so two clicks or two reviewers cannot both succeed.
        changed = conn.execute(
            "UPDATE proposals SET status = ? WHERE id = ? AND status = 'REVIEW_REQUIRED'",
            (status, proposal_id)).rowcount
        if not changed:
            raise NotReviewable(f"proposal {proposal_id} is not waiting for review")
        p = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
        if approve and p["amount"] and not (note or "").strip():
            current = conn.execute(
                "SELECT amount FROM active_rules WHERE jurisdiction = ? AND effective_date = ? "
                "ORDER BY version DESC LIMIT 1", (p["source"], p["effective_date"])).fetchone()
            if current and Decimal(current["amount"]) != Decimal(p["amount"]):
                # Raising here rolls back the status change above.
                raise NotReviewable(
                    f"this replaces the approved {current['amount']} for {p['effective_date']}; "
                    "approve again with a note explaining why")
        cdb.insert(conn, "decisions", {
            "proposal_id": proposal_id, "action": status, "reviewer": reviewer,
            "note": note, "decided_at": cdb.now()})
        rule_id = None
        # Approving an interpretation only records acknowledgement: it has no amount.
        if approve and p["amount"]:
            version = conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM rules "
                                   "WHERE jurisdiction = ?", (p["source"],)).fetchone()[0]
            rule_id = cdb.insert(conn, "rules", {
                "jurisdiction": p["source"], "version": version, "amount": p["amount"],
                "currency": p["currency"], "unit": p["unit"],
                "effective_date": p["effective_date"], "proposal_id": proposal_id,
                "approved_at": cdb.now()})
    evaluation.reevaluate_due()  # if this fails, the next scheduled run retries
    evaluation.run(trigger=f"review:{proposal_id}")
    return {"proposal_id": proposal_id, "status": status, "rule_id": rule_id}

def withdraw(rule_id: int, reviewer: str, note: str) -> dict:
    """Stop using an approved rule. The rule row itself is kept."""
    with cdb.transaction() as conn:
        rule = conn.execute("SELECT * FROM active_rules WHERE id = ?", (rule_id,)).fetchone()
        if rule is None:
            raise NotReviewable(f"rule {rule_id} does not exist or is already withdrawn")
        cdb.insert(conn, "rule_withdrawals", {
            "rule_id": rule_id, "reviewer": reviewer, "note": note, "withdrawn_at": cdb.now()})
        cdb.insert(conn, "decisions", {
            "proposal_id": rule["proposal_id"], "action": "WITHDRAWN", "reviewer": reviewer,
            "note": note, "decided_at": cdb.now()})
        conn.execute("UPDATE proposals SET status = 'WITHDRAWN' WHERE id = ?", (rule["proposal_id"],))
    evaluation.reevaluate_from(rule["effective_date"], f"withdraw:{rule_id}", rule["jurisdiction"])
    return {"rule_id": rule_id, "status": "WITHDRAWN"}
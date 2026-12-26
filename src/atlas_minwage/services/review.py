"""Human approval or rejection of proposals."""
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
        cdb.insert(conn, "decisions", {
            "proposal_id": proposal_id, "action": status, "reviewer": reviewer,
            "note": note, "decided_at": cdb.now()})
        p = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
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
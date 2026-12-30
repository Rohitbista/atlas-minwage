"""Save the compliance export and one complete audit trail from a running backend.

Read-only: it approves nothing. Make a change and approve it first, then run:
    python scripts/export_evidence.py
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import httpx

API = os.environ.get("ATLAS_API", "http://localhost:8000")
OUT = Path(__file__).resolve().parents[1] / "evidence"


def get(client: httpx.Client, path: str, **params) -> httpx.Response:
    response = client.get("/api/v1" + path, params=params)
    response.raise_for_status()
    return response


def find_trail(client: httpx.Client) -> dict | None:
    """The newest approved change that was detected on a page and changed employee results."""
    rules = get(client, "/rules").json()
    employees = [r["employee_id"] for r in get(client, "/evaluations").json()]
    histories = {e: get(client, f"/employees/{e}/history").json() for e in employees}
    for item in get(client, "/proposals/", status="APPROVED").json():
        proposal = get(client, f"/proposals/{item['id']}").json()
        rule = next((r for r in rules if r["proposal_id"] == proposal["id"]), None)
        if rule is None or not (proposal["diff"] and proposal["diff"]["diff"]):
            continue  # an acknowledgement, or the first copy of a page
        triggers = {f"rule:{rule['id']}", f"review:{proposal['id']}"}
        reevaluations = []
        for rows in histories.values():
            for i, row in enumerate(rows):
                if row["trigger"] in triggers:
                    before = next((r for r in reversed(rows[:i])
                                   if r["evaluation_date"] == row["evaluation_date"]), None)
                    reevaluations.append({"before": before, "after": row})
        if reevaluations:
            return {"detected_change": proposal.pop("diff"), "proposal": proposal,
                    "review_decisions": proposal.pop("decisions"), "rule_version": rule,
                    "reevaluations": reevaluations}
    return None


def main() -> None:
    with httpx.Client(base_url=API, timeout=90) as client:
        if not get(client, "/evaluations").json():
            raise SystemExit("No results for today. Import employees and run a check first.")
        OUT.mkdir(exist_ok=True)
        (OUT / "compliance.csv").write_bytes(get(client, "/evaluations", format="csv").content)
        print(f"Wrote {OUT / 'compliance.csv'}")
        trail = find_trail(client)
        if trail is None:
            raise SystemExit("No audit trail yet: approve a detected change that is already "
                             "effective and alters at least one employee's result.")
        trail = {"exported_at": datetime.now(timezone.utc).isoformat(), "backend": API} | trail
        (OUT / "audit_evidence.json").write_text(json.dumps(trail, indent=2), encoding="utf-8")
        print(f"Wrote {OUT / 'audit_evidence.json'} ({len(trail['reevaluations'])} re-evaluations)")


if __name__ == "__main__":
    main()
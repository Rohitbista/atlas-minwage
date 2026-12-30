"""Atlas frontend. It only calls the API; every decision stays in the backend."""
import os
from datetime import datetime, timezone

import httpx
import pandas as pd
import streamlit as st

API = os.environ.get("ATLAS_API", "http://localhost:8000")

DECISIONS = {
    "NON_COMPLIANT": ("🔴 Underpaid", "Paid below the approved minimum."),
    "REVIEW_REQUIRED": ("🟠 Needs a person", "Something is uncertain, so Atlas will not call it a pass."),
    "INSUFFICIENT_DATA": ("⚪ Missing data", "Pay, location or an approved rule is missing."),
    "COMPLIANT": ("🟢 Paid correctly", "At or above the approved minimum."),
}
CHANGES = {
    "rate_change": "A new or corrected wage rate. Approving it creates a rule.",
    "duplicate_of_approved_rule": "Repeats a rate you already approved.",
    "proposed_not_law": "Only a proposal. It is not law yet.",
    "irrelevant": "Information only. No effect on wages.",
    "non_rate_correction": "A correction that does not change the rate.",
    "interpretation": "Guidance or a ruling. Approving only records that you read it.",
    "unparsed": "Atlas could not understand this. Affected results wait for your decision.",
    "foreign_jurisdiction": "This notice belongs to a different authority.",
    "llm_escalation": "The AI second reader thinks this may affect the rule.",
}
FLAGS = {
    "FUTURE_EFFECTIVE": "Starts on a future date.",
    "RETROACTIVE": "Starts in the past, so earlier results will be recalculated.",
    "REVISES_EARLIER_PUBLICATION": "The source changed something it published before.",
    "LOWER_THAN_CURRENT_RATE": "Lower than the current rate. Check carefully.",
    "CONFLICTS_WITH_APPROVED_RULE": "Differs from an approved rate for the same date. A note is required.",
    "CONFLICTS_WITH_PENDING_PROPOSAL": "Another waiting item gives a different rate for this date.",
    "LLM_EXTRACTED": "The amount and date were suggested by AI. Verify them in the evidence.",
    "LLM_CHECK_FAILED": "The AI second check failed, so please read it yourself.",
}

JURISDICTIONS = {"federal": "Federal", "bellwether": "Bellwether"}

st.set_page_config(page_title="Atlas minimum wage", page_icon="⚖️", layout="wide")
st.markdown("""<style>
h1, h2, h3 {color:#123c4a; letter-spacing:-.01em;}
[data-testid="stSidebar"] {background:#e8f1f2;}
[data-testid="stMetric"] {border-top:3px solid #13808a; padding-top:.5rem;}
</style>""", unsafe_allow_html=True)


def api(method, path, **kwargs):
    try:
        response = httpx.request(method, API + path, timeout=90, **kwargs)
    except httpx.HTTPError as error:
        st.error(f"Cannot reach the backend at {API}. Start it, then reload. ({error})")
        st.stop()
    if response.is_error:
        try:
            detail = response.json().get("detail")
        except ValueError:
            detail = response.text
        st.error(f"The backend refused this: {detail}")
        st.stop()
    return response


def get(path, **params):
    return api("GET", path, params=params).json()


def done(message):
    st.session_state.flash = message
    st.rerun()


def table(rows, columns, empty, links=()):
    if not rows:
        st.info(empty)
        return
    frame = pd.DataFrame(rows).reindex(columns=list(columns)).rename(columns=columns)
    st.dataframe(frame, hide_index=True,
                 column_config={name: st.column_config.LinkColumn(name) for name in links})


def today():
    return datetime.now(timezone.utc).date()


def shortfall_status(result):
    """A shortfall is only confirmed when the answer itself is "underpaid"."""
    if not result["below_approved_minimum"]:
        return None
    return "Confirmed" if result["decision"] == "NON_COMPLIANT" else "Provisional"


def line_changes(diff):
    """Turn a text diff into before/after rows, labelled with the line above each change."""
    rows, label, old, new = [], "", [], []

    def flush():
        for i in range(max(len(old), len(new))):
            rows.append({"After the line": label,
                         "Before": old[i] if i < len(old) else "",
                         "Now": new[i] if i < len(new) else ""})
        old.clear()
        new.clear()

    for line in diff.splitlines()[2:]:  # skip the two file header lines
        if line.startswith("-"):
            old.append(line[1:])
        elif line.startswith("+"):
            new.append(line[1:])
        else:
            flush()
            label = "" if line.startswith("@@") else line[1:]
    flush()
    return rows


def show_changes(snapshot_id):
    result = get(f"/api/v1/snapshots/{snapshot_id}/diff")
    if not result["previous_snapshot_id"]:
        st.info("This is the first saved copy, so there is nothing to compare it with.")
        return
    if not result["diff"]:
        st.info("The visible text is the same.")
        return
    saved = {s["id"]: s["data"] or {} for s in get("/api/v1/snapshots/")}
    old, new = saved[result["previous_snapshot_id"]], saved[snapshot_id]

    if "rate_card" in old and "rate_card" in new:
        before, now = old["rate_card"], new["rate_card"]
        left, right = st.columns(2)
        difference = float(now["amount"]) - float(before["amount"])  # display only
        left.metric("Main rate on this page (AST per hour)", now["amount"],
                    f"{difference:+.2f} (was {before['amount']})" if difference else None)
        right.metric("Effective date", now["effective_date"])
        if before["effective_date"] != now["effective_date"]:
            right.caption(f"Was {before['effective_date']}")

        earlier = {n["notice_id"]: n for n in old["notices"]}
        current = {n["notice_id"]: n for n in new["notices"]}
        notes = []
        for key in {**current, **earlier}:
            a, b = earlier.get(key), current.get(key)
            if a != b:
                what = "Added" if not a else "Removed" if not b else "Edited"
                notes.append({"What": what, "Notice": key, "Title": (b or a)["title"],
                              "Text now": b["summary"] if b else ""})
        st.write("Notices")
        table(notes, {k: k for k in ("What", "Notice", "Title", "Text now")},
              "No notice was added, removed or edited.")
    else:
        st.warning("One of these copies could not be parsed. Read the changed lines below.")

    st.write("Every changed line")
    table(line_changes(result["diff"]),
          {k: k for k in ("After the line", "Before", "Now")}, "No changed lines.")


def overview():
    st.title("Is everyone paid at least the minimum wage?")
    st.write("Atlas watches two government websites. When a wage rule changes, you check it, "
             "and Atlas then rechecks the affected employees.")
    waiting = get("/api/v1/proposals/", status="REVIEW_REQUIRED")
    rules = [r for r in get("/api/v1/rules") if not r["withdrawn_at"]]
    results = get("/api/v1/evaluations")
    flags = get("/api/v1/flags")

    steps = st.columns(4)
    for column, title, value, text in zip(
        steps,
        ["1. Waiting for you", "2. Approved rules", "3. Employees checked today", "4. Open underpayment flags"],
        [len(waiting), len(rules), len(results), len(flags)],
        ["Changes found on the websites.", "Only these are used in calculations.",
         "Each gets one of four answers.", "Stay open until a clear pass."],
    ):
        column.metric(title, value)
        column.caption(text)

    st.subheader("What to do next")
    if not get("/api/v1/sources/health"):
        st.info("Open **Websites** and press **Check now** to read the two sources.")
    elif waiting:
        st.warning(f"Open **Review changes**. {len(waiting)} item(s) need your decision.")
    elif not results:
        st.info("Open **Employee results**, import the employees, then run the check.")
    else:
        st.success("Nothing is waiting. See **Employee results** for today's answers.")

    st.subheader("Today's answers")
    for column, (key, (label, meaning)) in zip(st.columns(4), DECISIONS.items()):
        column.metric(label, sum(r["decision"] == key for r in results))
        column.caption(meaning)

    with st.expander("How the calculation works"):
        st.markdown(
            "- A **Bellwether** employee is covered by federal and state rules. The **higher** minimum wins.\n"
            "- A **Federal Territory** employee is covered by the federal rule only.\n"
            "- Annual salary is turned into hourly pay: salary ÷ (weekly hours × 52).\n"
            "- Pay exactly equal to the minimum is a pass.\n"
            "- AI may help read a notice. It never approves a rule or calculates pay.")


def websites():
    st.title("Websites")
    st.write("Press the button to read both sites now. A saved copy is kept whenever the text changes.")
    if st.button("Check now", type="primary"):
        with st.spinner("Reading both websites..."):
            st.session_state.check = api("POST", "/live-check").json()
    for r in st.session_state.get("check", []):
        if r["status"] == "failed":
            st.error(f"{r['source']}: could not be read. {r['error']}")
        else:
            meaning = {"unchanged": "nothing changed", "changed": "the page changed",
                       "baseline": "first copy saved"}[r["status"]]
            st.success(f"{r['source']}: {meaning}")
    st.subheader("Health")
    table(get("/api/v1/sources/health"),
          {"source": "Source", "last_success_at": "Last successful read (UTC)",
           "consecutive_failures": "Failures in a row", "last_error": "Last error"},
          "Neither site has been checked yet.")
    st.subheader("Saved copies")
    snapshots = get("/api/v1/snapshots/")
    if not snapshots:
        st.info("No copies saved yet.")
        return
    chosen = st.selectbox("Choose a copy", snapshots,
                          format_func=lambda s: f"#{s['id']} {s['source']}, {s['fetched_at'][:19]}")
    show_changes(chosen["id"])


def review():
    st.title("Review changes")
    st.write("Nothing becomes a rule until you approve it here.")
    status = st.selectbox("Show", ["REVIEW_REQUIRED", "APPROVED", "REJECTED", "DISCOVERED",
                                   "SUPERSEDED", "WITHDRAWN"],
                          format_func=lambda s: s.replace("_", " ").capitalize())
    items = get("/api/v1/proposals/", status=status)
    if not items:
        st.info("No items with this status.")
        return
    chosen = st.selectbox(
        "Item", items,
        format_func=lambda p: f"#{p['id']} {p['source']}: {p['amount'] or 'no amount'} "
                              f"from {p['effective_date'] or 'no date'} ({p['change_type']})")
    p = get(f"/api/v1/proposals/{chosen['id']}")

    st.info(CHANGES.get(p["change_type"], p["change_type"]))
    for flag in p["flags"]:
        st.warning(FLAGS.get(flag, flag))
    jurisdiction = JURISDICTIONS[p["source"]]
    if p["change_type"] == "foreign_jurisdiction":
        jurisdiction = "Unclear"
        st.caption(f"Published on the {JURISDICTIONS[p['source']]} website.")
    j, a, b, c = st.columns(4)
    j.metric("Jurisdiction", jurisdiction)
    a.metric("Hourly amount (AST)", p["amount"] or "None")
    b.metric("Starts on", p["effective_date"] or "Not stated")
    c.metric("Published", p["published_date"] or "Not stated")
    st.subheader("Evidence from the website")
    st.text(p["evidence"])
    st.link_button("Open the source website", p["source_url"])
    with st.expander("What changed on the page", expanded=True):
        show_changes(p["snapshot_id"])
    if p["llm"]:
        with st.expander("What the AI second reader said (advice only)"):
            st.json(p["llm"])
    if p["decisions"]:
        st.subheader("Decision history")
        table(p["decisions"], {"action": "Action", "reviewer": "By", "note": "Note",
                               "decided_at": "When (UTC)"}, "")

    if p["status"] == "REVIEW_REQUIRED":
        with st.form(f"decide-{p['id']}"):
            reviewer = st.text_input("Your name")
            note = st.text_area("Note")
            left, right = st.columns(2)
            approve = left.form_submit_button(
                "Approve rule" if p["amount"] else "Acknowledge", type="primary")
            reject = right.form_submit_button("Reject")
        if approve or reject:
            if not reviewer.strip():
                st.error("Enter your name first.")
                return
            action = "approve" if approve else "reject"
            api("POST", f"/api/v1/proposals/{p['id']}/{action}",
                json={"reviewer": reviewer.strip(), "note": note.strip() or None})
            done(f"Item #{p['id']}: {action} saved. Employees have been rechecked.")


def rules_page():
    st.title("Rules")
    st.write("Every approved version is kept. A withdrawn rule stays visible but is no longer used.")
    rules = get("/api/v1/rules")
    table(rules, {"jurisdiction": "Jurisdiction", "version": "Version", "amount": "AST per hour",
                  "effective_date": "Starts on", "approved_at": "Approved (UTC)",
                  "withdrawn_at": "Withdrawn (UTC)", "withdrawal_note": "Why withdrawn",
                  "source_url": "Source"},
          "No rules yet. Approve a change first.", links=["Source"])
    if rules:
        st.subheader("Source and evidence")
    for r in rules:
        title = (f"{JURISDICTIONS[r['jurisdiction']]} v{r['version']}: {r['amount']} "
                 f"from {r['effective_date']}")
        with st.expander(title + (" (withdrawn)" if r["withdrawn_at"] else "")):
            st.text(r["evidence"])
            st.markdown(f"Source: <{r['source_url']}>")
    active = [r for r in rules if not r["withdrawn_at"]]
    if active:
        with st.expander("Withdraw a rule"):
            with st.form("withdraw"):
                rule = st.selectbox("Rule", active, format_func=lambda r:
                                    f"{r['jurisdiction']} v{r['version']}: {r['amount']}")
                reviewer = st.text_input("Your name")
                note = st.text_input("Reason")
                submitted = st.form_submit_button("Withdraw rule")
            if submitted:
                if not (reviewer.strip() and note.strip()):
                    st.error("Enter your name and a reason.")
                    return
                api("POST", f"/api/v1/rules/{rule['id']}/withdraw",
                    json={"reviewer": reviewer.strip(), "note": note.strip()})
                done("Rule withdrawn. Affected employees have been rechecked.")


def employees():
    st.title("Employee results")
    day = st.date_input("Check pay as of", today())
    left, right = st.columns(2)
    if left.button("Import employees"):
        count = api("POST", "/api/v1/employees/import").json()["imported"]
        done(f"Imported {count} employees.")
    if right.button("Run check for this date", type="primary"):
        api("POST", "/api/v1/evaluations/run", params={"day": day.isoformat()})
        done(f"Check finished for {day}.")
    results = get("/api/v1/evaluations", day=day.isoformat())
    if not results:
        st.info("No results for this date. Import employees, then run the check.")
        return
    picked = st.multiselect("Filter by answer", list(DECISIONS), format_func=lambda d: DECISIONS[d][0])
    shown = [r | {
        "answer": DECISIONS[r["decision"]][0],
        "shortfall_status": shortfall_status(r),
        "minimum_from": JURISDICTIONS.get(r["controlling_jurisdiction"]),
        "rule_version": r["controlling_rule_version"] and f"v{r['controlling_rule_version']}",
        "calculated": r["evaluated_at"][:19].replace("T", " "),
    } for r in results if not picked or r["decision"] in picked]
    if any(r["shortfall_status"] == "Provisional" for r in shown):
        st.warning("Some shortfalls are provisional: those employees are below an approved minimum, "
                   "but their answer is not final yet.")
    table(shown, {"employee_id": "Employee", "work_jurisdiction": "Location", "answer": "Answer",
                  "currency": "Currency", "actual_hourly_wage": "Hourly pay",
                  "controlling_minimum": "Minimum", "hourly_shortfall": "Short per hour",
                  "weekly_underpayment": "Short per week", "shortfall_status": "Shortfall is",
                  "minimum_from": "Minimum set by", "rule_version": "Rule version",
                  "source_url": "Source", "calculated": "Calculated (UTC)"},
          "No employee has that answer.", links=["Source"])
    csv = api("GET", "/api/v1/evaluations", params={"day": day.isoformat(), "format": "csv"}).text
    st.download_button("Download all results (CSV)", csv, f"compliance-{day}.csv", "text/csv")

    st.subheader("Why did an employee get this answer?")
    if not shown:
        return
    r = st.selectbox("Employee", shown, format_func=lambda r: f"{r['employee_id']}: {r['answer']}")
    st.write(DECISIONS[r["decision"]][1])
    if r["shortfall_status"] == "Provisional":
        st.warning(f"Provisional shortfall: {r['hourly_shortfall']} {r['currency']} per hour below "
                   "the approved minimum. It can change once the open issues below are resolved.")
    elif r["shortfall_status"]:
        st.error(f"Confirmed shortfall: {r['hourly_shortfall']} {r['currency']} per hour.")
    if r["minimum_from"]:
        st.write(f"Minimum used: {r['controlling_minimum']} AST per hour, {r['minimum_from']} rule "
                 f"{r['rule_version']}. Calculated {r['calculated']} UTC.")
        st.markdown(f"Source: <{r['source_url']}>")
    else:
        st.write(f"No approved minimum applied. Calculated {r['calculated']} UTC.")
    for line in r["trace"]:
        st.text("• " + line)
    st.write("Rules considered")
    table(r["candidate_rules"], {"jurisdiction": "Jurisdiction", "version": "Version",
                                 "amount": "Minimum", "effective_date": "Starts on"},
          "No approved rule applied.")
    if r["evidence"]:
        st.caption("Evidence for the minimum used")
        st.text(r["evidence"])
    with st.expander("Data used and past results"):
        st.json(r["inputs"])
        past = [h | {"minimum": h["result"]["controlling_minimum"]}
                for h in get(f"/api/v1/employees/{r['employee_id']}/history")]
        table(past, {"evaluation_date": "Pay date", "decision": "Answer", "minimum": "Minimum",
                     "trigger": "Caused by", "evaluated_at": "Calculated (UTC)"}, "No history.")


def flags_page():
    st.title("Underpayment flags")
    st.write("A flag opens when pay is below an approved minimum. There is at most one open flag "
             "per employee, and only a clear pass for today closes it.")
    everything = st.toggle("Include closed flags")
    table(get("/api/v1/flags", open_only=not everything),
          {"employee_id": "Employee", "opened_at": "Opened (UTC)", "closed_at": "Closed (UTC)"},
          "No flags to show.")


if "flash" in st.session_state:
    st.success(st.session_state.pop("flash"))

PAGES = {"Overview": overview, "Websites": websites, "Review changes": review,
         "Rules": rules_page, "Employee results": employees, "Underpayment flags": flags_page}
st.sidebar.title("⚖️ Atlas")
PAGES[st.sidebar.radio("Go to", list(PAGES))]()
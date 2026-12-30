# Atlas: self-updating minimum-wage compliance layer

Atlas watches two wage publications for the fictional country of Asteria, turns changes into proposed rules, waits for a person to approve them, and then decides deterministically whether each employee is paid at least the applicable minimum.

**Principle:** when something is missing, stale or unclear, Atlas abstains (`INSUFFICIENT_DATA` or `REVIEW_REQUIRED`) instead of passing the employee. The gaps in that principle are listed under [Known limitations](#known-limitations).

All agencies, rates and employees are synthetic. Do not use this for real payroll or legal decisions.

## Contents

- [Quick start](#quick-start)
- [Web interface](#web-interface)
- [The workflow](#the-workflow)
- [Replaying a change](#replaying-a-change)
- [Architecture](#architecture)
- [Decision rules](#decision-rules)
- [API](#api)
- [Tests](#tests)
- [Research memo](#research-memo)
- [Product questions](#product-questions)
- [Assumptions](#assumptions)
- [Known limitations](#known-limitations)
- [TODO](#todo)
- [Submission notes](#submission-notes)

## Quick start

Requires [uv](https://docs.astral.sh/uv/) and Python 3.13 or later. Run all commands from the project folder.

```bash
uv sync
cp .env.example .env

mkdir -p data
cp /path/to/synthetic_employee_system_of_record.xlsx data/
```

Start the backend:

```bash
uv run atlas-minwage
```

In a second terminal, start the web interface:

```bash
uv run --env-file .env streamlit run frontend/streamlit_app.py
```

Open <http://localhost:8501>. Interactive API docs are at <http://localhost:8000/docs>.

The monitor runs once at startup and then every 15 minutes.

### Configuration

Set these in the environment or in a `.env` file.

| Variable | Default | Purpose |
|---|---|---|
| `CHECK_INTERVAL_MINUTES` | `15` | How often the sources are fetched |
| `ATLAS_API` | `http://localhost:8000` | Backend API address used by the Streamlit frontend |
| `GROQ_API_KEY` | unset | Enables the optional LLM second reader |
| `LLM_MODEL` | `openai/gpt-oss-20b` | Model used by the second reader |
| `ATLAS_DB` | `data/atlas.db` | Database path. The dataset is read from the same folder |
| `ATLAS_REPLAY_DIR` | unset | Read saved pages instead of the live sites. Uses `data/replay.db` unless `ATLAS_DB` is set |

Atlas works without an API key. Unclear notices then go to a person on the rules' judgement alone.

## Web interface

The frontend (`frontend/streamlit_app.py`) only calls the API. Every decision is made in the backend.

| Page | What you can do |
|---|---|
| Overview | See pending reviews, approved rules, today's results, open flags and the next step |
| Websites | Check both sources now, see source health, compare saved copies |
| Review changes | Read the evidence, warnings and page changes, then approve, acknowledge or reject |
| Rules | See every approved version and withdraw a rule with a reason |
| Employee results | Import employees, evaluate a date, filter, download CSV, see the trace and history |
| Underpayment flags | See open flags, and closed ones if wanted |

For a first run:

1. **Websites** → **Check now**.
2. **Review changes** → approve both rate cards.
3. **Employee results** → **Import employees**, then **Run check for this date**.

## The workflow

The same steps through the API:

On a fresh database, every employee is `INSUFFICIENT_DATA` until rules are approved.

```bash
API=http://localhost:8000/api/v1

# 1. Load employees
curl -X POST $API/employees/import

# 2. Check both sources now
curl -X POST http://localhost:8000/live-check

# 3. See what is waiting for review
curl "$API/proposals/?status=REVIEW_REQUIRED"
curl $API/proposals/1          # evidence, source diff and decision history

# 4. Approve or reject (use an ID from step 3)
curl -X POST $API/proposals/1/approve \
  -H 'Content-Type: application/json' \
  -d '{"reviewer": "your-name", "note": "checked against source"}'

# 5. Inspect and export results
curl $API/evaluations
curl "$API/evaluations?format=csv" -o compliance.csv
curl $API/flags

# 6. Audit trail
curl $API/rules
curl $API/employees/AST-0001/history
curl $API/snapshots/
```

Approval triggers re-evaluation. A future-dated rule is stored at approval and applied by the first check on or after its effective date (UTC).

## Replaying a change

Use this to demonstrate the update loop without waiting for the sites to change.

```bash
mkdir -p replay
curl -sL https://asterian-federal-wage-site.vercel.app/ -o replay/federal.html
curl -sL https://bellwether-state-wage-site.vercel.app/ -o replay/bellwether.html

ATLAS_REPLAY_DIR=replay uvicorn atlas_minwage.app.server:app --port 8000
```

1. Import employees, run a check and approve both rate-card proposals.
2. Edit the rate-card amount in `replay/federal.html`.
3. `POST /live-check`. The source reports `changed`, and a new proposal is flagged `REVISES_EARLIER_PUBLICATION` and `CONFLICTS_WITH_APPROVED_RULE`.
4. All employees move to `REVIEW_REQUIRED` while it is pending.
5. Approve without a note: the API returns `409`.
6. Approve with a note: a new rule version is created and employees are re-evaluated.
7. `POST /api/v1/rules/{id}/withdraw`: results return to the previous rule, and the withdrawn version stays in the registry.

Delete `data/replay.db` to start over.

## Architecture

```
Federal site ─┐
              ├─► monitor ─► snapshot + diff ─► parser ─► ingest ─► proposals
Bellwether ───┘                                             ▲           │
                                               LLM (optional)           ▼
                                                                  human review
                                                                        │
employees (xlsx) ─► import ─► evaluation ◄── versioned rules ◄──────────┘
                                  │
                                  ▼
                       engine ─► results, history, flags
```

The web interface talks to the backend over the HTTP API only.

```
frontend/
└── streamlit_app.py       Web interface
tests/                     Automated tests (see Tests)
src/atlas_minwage/
├── app/
│   ├── server.py          FastAPI app and scheduler
│   └── routes/            snapshots, proposals, compliance
├── config/settings.py     Environment settings
├── database/
│   ├── db.py              SQLite connection and snapshot table
│   ├── snapshot_db.py     Snapshot queries
│   └── compliance_db.py   Proposals, rules, employees, evaluations, flags
└── services/
    ├── monitor.py         Fetch, hash, compare, health
    ├── parser.py          Page text to rate card and notices
    ├── ingest.py          Classify notices and create proposals
    ├── llm.py             Second reader for unclear notices
    ├── review.py          Approve, reject, withdraw
    ├── evaluation.py      Import, runs, re-evaluation, flags
    ├── engine.py          Pure compliance logic
    └── snapshots.py       History and diffs
```

### Data flow

1. **Fetch.** Visible text is extracted and hashed. Markup and script changes are ignored. A failed fetch, or a page without "per hour", never replaces a good snapshot.
2. **Snapshot.** Changed text is saved with the raw HTML, URL, time and hash.
3. **Extract.** The parser reads the rate card and each notice.
4. **Classify.** Deterministic rules label each new or revised item.
5. **Review.** Only an approval with an amount creates a rule.
6. **Evaluate.** The engine takes employee data, approved rules, pending proposals and source freshness. It has no database, network or clock access.
7. **Record.** A history row is written only when an employee's result changes.

### Classification

| Notice | Result | Holds evaluations? |
|---|---|---|
| Proposed rule or open comment period | `DISCOVERED` | No |
| Informational only | `DISCOVERED` | No |
| Correction stating the rate is unchanged, with no date or rate | `DISCOVERED` | No |
| Same amount and date as an approved rule | `DISCOVERED` (duplicate) | No |
| Final or corrected notice with exactly one rate and date | `REVIEW_REQUIRED` | Yes, once effective, if it would change the current rate |
| Interpretation or ruling | `REVIEW_REQUIRED` | No |
| Unparsed, wrong jurisdiction prefix, or escalated by the LLM | `REVIEW_REQUIRED` | Yes |

Proposal states are `DISCOVERED`, `REVIEW_REQUIRED`, `APPROVED`, `REJECTED`, `SUPERSEDED` and `WITHDRAWN`.

## Decision rules

### States

Checked in this order:

| State | Meaning |
|---|---|
| `INSUFFICIENT_DATA` | Work location, pay data or an approved rule is missing |
| `REVIEW_REQUIRED` | A relevant proposal is pending, a source is stale, or the employee record is unusual (not AST, not Covered, not Active, not yet started) |
| `NON_COMPLIANT` | Wage is below the controlling minimum |
| `COMPLIANT` | Wage is equal to or above the controlling minimum |

An employee who is below an approved minimum but held for review still shows the shortfall (marked provisional) and still gets a flag.

### Jurisdiction and effective date

- Federal Territory: federal rules.
- Bellwether: federal and Bellwether rules. The **higher** amount controls.
- Within a jurisdiction, the latest effective date on or before the evaluation date wins. For the same date, the newest version wins.

### Money and equality

- Arithmetic uses `Decimal`, never floats.
- Annual salary is converted as `salary / (weekly hours × 52)`.
- **A wage equal to the minimum is compliant.** The comparison uses the unrounded wage.
- The displayed wage is rounded **down** to 0.01.
- Hourly shortfall and weekly underpayment are rounded **up** to 0.01, so a real underpayment never shows as 0.00.
- Weekly underpayment is the unrounded shortfall × scheduled weekly hours.

## API

| Method | Path | Purpose |
|---|---|---|
| POST | `/live-check` | Run the monitor now |
| GET | `/api/v1/snapshots/` | All snapshots |
| GET | `/api/v1/snapshots/{source}` | History for `federal` or `bellwether` |
| GET | `/api/v1/snapshots/{source}/latest` | Latest snapshot |
| GET | `/api/v1/snapshots/{id}/diff` | Change from the previous snapshot |
| GET | `/api/v1/proposals/?status=` | List proposals |
| GET | `/api/v1/proposals/{id}` | Evidence, diff and decisions |
| POST | `/api/v1/proposals/{id}/approve` | Approve |
| POST | `/api/v1/proposals/{id}/reject` | Reject |
| GET | `/api/v1/rules` | Rule registry, including withdrawn versions |
| POST | `/api/v1/rules/{id}/withdraw` | Stop using a rule (`reviewer` and `note` required) |
| POST | `/api/v1/employees/import` | Load the dataset from `data/` |
| POST | `/api/v1/evaluations/run?day=` | Evaluate for today or a given date |
| GET | `/api/v1/evaluations?day=&format=csv` | Latest results as JSON or CSV |
| GET | `/api/v1/employees/{id}/history` | Evaluation history |
| GET | `/api/v1/flags?open_only=` | Underpayment flags |
| GET | `/api/v1/sources/health` | Last check, last success, failure count |

## Tests

```bash
pytest
```

Each test uses an empty temporary database. Network calls to the sources and to Groq are blocked, fake pages stand in for both sites, and no API key is needed.

| File | Covers |
|---|---|
| `test_engine.py` | Threshold equality, rounding, salary conversion, federal and state overlap, effective dates, missing or invalid data, stale and pending holds |
| `test_monitoring.py` | Change detection and diffs, classification, superseded proposals, failed fetches, stale sources, repeated checks |
| `test_workflow.py` | Approval, rejection, versioning, withdrawal, future-effective and retroactive rules, affected employees, flags and history |
| `test_llm.py` | The second reader can escalate or suggest, but cannot approve; LLM failure |
| `test_api_and_dataset.py` | Review endpoints, CSV export, withdrawal note, and the supplied dataset against an independent calculation |
| `conftest.py`, `helpers.py` | Isolation, fake sites and shared set-up |

The dataset test is skipped unless `data/synthetic_employee_system_of_record.xlsx` exists.

## Research memo

Based on both sites as read on 29 December 2026.

### The sources

| | Federal Wage Authority | Bellwether Department of Labor |
|---|---|---|
| Authoritative for | Federal minimum | Bellwether state minimum |
| Notice IDs | `AFWA-` | `BDL-` |
| Publishes | Daily rate card and notices | Daily rate card and notices |
| Feed or API | None, HTML only | None, HTML only |

Each site also displays the other jurisdiction's rate. Atlas ignores it and takes each rate only from its own authority.

### Precedence

Bellwether's ruling BDL-2026-0121 says the higher state rate applies where it exceeds the federal rate, for covered work performed in Bellwether. BDL-2026-0108 extends this to qualifying remote work physically performed there. Atlas applies the higher of the two approved rates, using `work_state` as the place of work.

### Effective dates

The **effective date** decides when a rule applies. Publication date is kept as provenance only. Both sites had already published 2027 rates (federal 13.25, Bellwether 17.50, effective 1 January 2027) in August 2026.

### Edge cases

- **Daily rate card against annual notices.** On 29 December the rate cards read 13.47 (above the announced 2027 federal rate) and 17.19 (below the announced 2027 state rate). On 1 January a daily rate and a 2027 notice may share an effective date with different amounts. Atlas does not choose: it flags the conflict, requires a note, and the latest approved version controls. A compliance reviewer should decide which publication governs.
- **Proposals** are never treated as law.
- **Non-rate corrections** such as AFWA-2026-0038 (coverage table threshold) are recorded without creating a rule. Atlas does not model employer size.
- **Operational news** such as BDL-2026-0099 is recorded as informational.

## Product questions

**How do you establish that a source is authoritative?**
The two URLs are fixed in code, as named in the brief. Each is authoritative only for its own jurisdiction and notice prefix. A real system would also need a reviewed source allowlist and verification of each publisher.

**How do you identify meaningful changes without treating every edit as a rule change?**
Three filters: only visible text is hashed; each rate card and notice has its own fingerprint, so only new or revised items go further; and classification separates proposals, news and non-rate corrections from rate changes.

**What does AI decide, and what stays deterministic?**
The LLM reads only notices that the rules could not parse or had set aside as non-rate corrections or irrelevant. It can escalate an item or suggest a value, which is kept only if that amount and date appear in the notice. It cannot approve, lower a warning or take part in the calculation. Parsing, classification, precedence, arithmetic and decisions are deterministic.

**How do you resolve overlapping federal and state rules?**
The latest effective rule is chosen in each jurisdiction, then the higher amount controls. Both candidates are included in the result.

**How do corrections, future-effective and retroactive changes behave?**

- A revised publication supersedes its pending proposal. Approved rules are never edited: a correction is a new version, and replacing an amount requires a note.
- A future-effective rule is stored on approval and applied when its date arrives.
- A retroactive rule re-evaluates today and every previously evaluated date from its effective date, using the employee inputs recorded for that date.

**Which employees are re-evaluated after an approved change?**
A federal change affects everyone. A Bellwether change affects Bellwether employees. Scheduled runs also check everyone, to catch staleness and data changes.

**How do you prevent duplicate flags while keeping history?**
A unique index allows one open flag per employee. It closes only on a clear `COMPLIANT` result for today, and closed flags are kept. Evaluation history is append-only and gains a row only when the result changes. Repeated fetches, items and approvals are also idempotent.

**How would you monitor stale sources, extraction failures and schema changes?**
Today: `/sources/health` records the last success and consecutive failures. A source with no successful fetch since 00:00 UTC holds the affected evaluations. A page that fetches but cannot be parsed creates a review proposal. Still needed: alerting, a check on the page's own "as of" date, and a count of notices found against notice IDs present.

**What must change before processing real payroll data?**

- Authentication, roles and verified reviewer identity, with two-person approval for rules.
- Effective-dated employee records from payroll, using actual hours worked.
- Legal review of coverage, exemptions, precedence and local time zones.
- A production database, backups, migrations and tamper-evident audit logs.
- Encryption, access control and retention rules for personal data.
- Alerting, monitoring and a tested recovery procedure.

## Assumptions

- The workbook's `work_country` and `work_state` give the legal place of work.
- Currency is AST and rates are hourly.
- Dates and the daily boundary are in UTC. The federal site states that rates update daily at 00:00 UTC. The freshness check applies that time to both sources.
- Salaried staff work their scheduled hours, 52 weeks a year.
- Only the fields needed for a decision are imported. Names, contact details, national IDs and bank tokens are not stored.

## Known limitations

**Can cause a false pass or a missed change**

- A notice whose ID does not start with `AFWA-` or `BDL-` is silently dropped or ignored.
- A day missed during downtime cannot be recovered from the page. A past date with no approved daily rate uses the previous rate.
- Freshness means the fetch succeeded, not that the page shows today's rate.
- Pending interpretations and rulings do not hold evaluations.
- Rejecting a parser-failure proposal releases the hold even if the page is still unreadable.
- A notice removed from a page shows in the diff but creates no proposal.

**Operational**

- A reviewer cannot type in an amount or date. If the parser cannot read a real rate change, the reviewer can acknowledge or reject it but cannot turn it into a rule.
- Each day's rate card is a new proposal, so someone must approve rates daily. Until then, a changed rate holds the affected employees.
- The rate card and a notice can announce the same rate, and approving both creates two identical versions.
- An item classified as `DISCOVERED` cannot be promoted to review by hand.
- Re-running a past date uses the current review queue, not the one that existed then.
- Re-importing does not remove employees who are no longer in the file.
- The parser depends on the current page layout.

**Security**

- No authentication. The reviewer name is free text.
- `main()` in `server.py` binds to `0.0.0.0`. To stay on localhost, start the backend with `uv run uvicorn atlas_minwage.app.server:app --port 8000` instead.
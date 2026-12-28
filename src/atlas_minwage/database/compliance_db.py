"""Schema and queries for proposals, rules, employees, evaluations and flags."""
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal

from .db import closing, _connect

SCHEMA = """
CREATE TABLE IF NOT EXISTS processed_snapshots (
    snapshot_id INTEGER PRIMARY KEY, processed_at TEXT NOT NULL, error TEXT);
CREATE TABLE IF NOT EXISTS source_health (
    source TEXT PRIMARY KEY, last_checked_at TEXT NOT NULL, last_success_at TEXT,
    last_error TEXT, consecutive_failures INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, origin TEXT NOT NULL,
    item_key TEXT NOT NULL, fingerprint TEXT NOT NULL, change_type TEXT NOT NULL,
    status TEXT NOT NULL, amount TEXT, currency TEXT, unit TEXT, effective_date TEXT,
    published_date TEXT, source_url TEXT NOT NULL, evidence TEXT NOT NULL,
    flags TEXT NOT NULL, snapshot_id INTEGER NOT NULL, created_at TEXT NOT NULL, llm TEXT);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, proposal_id INTEGER NOT NULL, action TEXT NOT NULL,
    reviewer TEXT NOT NULL, note TEXT, decided_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT, jurisdiction TEXT NOT NULL, version INTEGER NOT NULL,
    amount TEXT NOT NULL, currency TEXT NOT NULL, unit TEXT NOT NULL,
    effective_date TEXT NOT NULL, proposal_id INTEGER NOT NULL UNIQUE,
    approved_at TEXT NOT NULL, UNIQUE (jurisdiction, version));
CREATE TRIGGER IF NOT EXISTS rules_no_update BEFORE UPDATE ON rules
    BEGIN SELECT RAISE(ABORT, 'rules are append-only'); END;
CREATE TRIGGER IF NOT EXISTS rules_no_delete BEFORE DELETE ON rules
    BEGIN SELECT RAISE(ABORT, 'rules are append-only'); END;
CREATE TABLE IF NOT EXISTS rule_withdrawals (
    rule_id INTEGER PRIMARY KEY, reviewer TEXT NOT NULL, note TEXT NOT NULL, withdrawn_at TEXT NOT NULL);
CREATE VIEW IF NOT EXISTS active_rules AS
    SELECT * FROM rules WHERE id NOT IN (SELECT rule_id FROM rule_withdrawals);
CREATE TABLE IF NOT EXISTS rule_activations (rule_id INTEGER PRIMARY KEY, activated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS employees (
    employee_id TEXT PRIMARY KEY, work_country TEXT, work_state TEXT, pay_basis TEXT,
    hourly_rate TEXT, annual_salary TEXT, weekly_hours TEXT, currency TEXT,
    status TEXT, coverage TEXT, start_date TEXT);
CREATE TABLE IF NOT EXISTS evaluations (
    id INTEGER PRIMARY KEY AUTOINCREMENT, employee_id TEXT NOT NULL,
    evaluation_date TEXT NOT NULL, decision TEXT NOT NULL, fingerprint TEXT NOT NULL,
    trigger TEXT NOT NULL, evaluated_at TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS flags (
    id INTEGER PRIMARY KEY AUTOINCREMENT, employee_id TEXT NOT NULL, opened_at TEXT NOT NULL,
    opened_evaluation_id INTEGER NOT NULL, closed_at TEXT, closed_evaluation_id INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_flag ON flags (employee_id) WHERE closed_at IS NULL;
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def init_compliance_db() -> None:
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        columns = [row["name"] for row in conn.execute("PRAGMA table_info(proposals)")]
        if "llm" not in columns:  # database created by an earlier version
            conn.execute("ALTER TABLE proposals ADD COLUMN llm TEXT")


@contextmanager
def transaction():
    """Commit on success, roll back on any error."""
    with closing(_connect()) as conn, conn:
        yield conn


def query(sql: str, args: tuple = ()) -> list[dict]:
    with closing(_connect()) as conn:
        return [dict(row) for row in conn.execute(sql, args).fetchall()]


def insert(conn, table: str, values: dict) -> int:
    # Table and column names come from our code only, never from a request or a page.
    columns = ", ".join(values)
    marks = ", ".join("?" * len(values))
    cursor = conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(values.values()))
    return cursor.lastrowid


def record_check(source: str, error: str | None) -> None:
    at = now()
    with transaction() as conn:
        conn.execute(
            """INSERT INTO source_health VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(source) DO UPDATE SET
                 last_checked_at = excluded.last_checked_at,
                 last_success_at = COALESCE(excluded.last_success_at, last_success_at),
                 last_error = excluded.last_error,
                 consecutive_failures = CASE WHEN excluded.last_error IS NULL
                     THEN 0 ELSE consecutive_failures + 1 END""",
            (source, at, None if error else at, error, 1 if error else 0),
        )


def pending_snapshots() -> list[dict]:
    """Saved snapshots not yet turned into proposals, oldest first."""
    return query(
        "SELECT id, source, url, text FROM snapshots WHERE id NOT IN "
        "(SELECT snapshot_id FROM processed_snapshots) ORDER BY id"
    )


def _decode(row: dict, rules: list[dict], pending: list[dict]) -> dict:
    """Warnings that depend on rules and other proposals are worked out at read time."""
    row["flags"] = json.loads(row["flags"])
    row["llm"] = json.loads(row["llm"]) if row["llm"] else None
    if row["status"] == "REVIEW_REQUIRED" and row["amount"]:
        amount = Decimal(row["amount"])
        earlier = [r for r in rules if r["jurisdiction"] == row["source"]
                   and r["effective_date"] <= row["effective_date"]]
        if earlier:
            current = max(earlier, key=lambda r: (r["effective_date"], r["version"]))
            if amount < Decimal(current["amount"]):
                row["flags"].append("LOWER_THAN_CURRENT_RATE")
            if (current["effective_date"] == row["effective_date"]
                    and amount != Decimal(current["amount"])):
                row["flags"].append("CONFLICTS_WITH_APPROVED_RULE")
        if any(p["source"] == row["source"] and p["effective_date"] == row["effective_date"]
               and Decimal(p["amount"]) != amount for p in pending):
            row["flags"].append("CONFLICTS_WITH_PENDING_PROPOSAL")
    return row


def _context() -> tuple[list[dict], list[dict]]:
    return (query("SELECT * FROM active_rules"),
            query("SELECT source, amount, effective_date FROM proposals "
                  "WHERE status = 'REVIEW_REQUIRED' AND amount IS NOT NULL"))


def get_proposals(status: str | None = None) -> list[dict]:
    rows = query("SELECT * FROM proposals WHERE (? IS NULL OR status = ?) ORDER BY id DESC",
                 (status, status))
    rules, pending = _context()
    return [_decode(row, rules, pending) for row in rows]


def get_proposal(proposal_id: int) -> dict | None:
    rows = query("SELECT * FROM proposals WHERE id = ?", (proposal_id,))
    if not rows:
        return None
    _decode(rows[0], *_context())
    rows[0]["decisions"] = query("SELECT * FROM decisions WHERE proposal_id = ? ORDER BY id",
                                 (proposal_id,))
    return rows[0]


def get_rules() -> list[dict]:
    """Rules the engine may use. Withdrawn rules are left out."""
    return query(
        "SELECT r.*, p.source_url, p.evidence, p.snapshot_id, p.published_date "
        "FROM active_rules r JOIN proposals p ON p.id = r.proposal_id ORDER BY r.id"
    )


def get_registry() -> list[dict]:
    """Every rule version ever approved, including withdrawn ones."""
    return query(
        "SELECT r.*, p.source_url, p.evidence, p.snapshot_id, p.published_date, "
        "w.withdrawn_at, w.reviewer AS withdrawn_by, w.note AS withdrawal_note "
        "FROM rules r JOIN proposals p ON p.id = r.proposal_id "
        "LEFT JOIN rule_withdrawals w ON w.rule_id = r.id ORDER BY r.id"
    )
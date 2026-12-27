import re
from datetime import datetime

NOTICE_ID = re.compile(r"(AFWA|BDL)-\d{4}-\d{4}")
END_OF_SUMMARY = ("Published", "Comment period open", "Informational only")
DATE = r"[A-Z][a-z]+ \d{1,2}, \d{4}"


def _iso(value: str) -> str:
    return datetime.strptime(value, "%B %d, %Y").date().isoformat()


def _find(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text)
    return match.group(1) if match else None


def _rate_card(text: str) -> dict:
    match = re.search(rf"(\d+\.\d{{2}})\nAST per hour\nEffective\n({DATE})", text)
    if not match:
        raise ValueError("rate card not found")
    updated = _find(rf"(?:Last updated|Rate as of)\n({DATE})", text)
    return {
        "amount": match.group(1),  # string, to avoid float rounding
        "currency": "AST",
        "unit": "hour",
        "effective_date": _iso(match.group(2)),
        "published_date": _iso(updated) if updated else None,  # the page's own "as of" date
        "rule_id": _find(r"Rule ID\n(\S+)", text),
        "source_version": _find(r"Rule ID\n\S+\nSource version\n(\S+)", text),
    }


def _notices(lines: list[str]) -> list[dict]:
    notices = []
    # Layout: type, date, ID, title, summary..., status
    starts = [i for i, line in enumerate(lines) if i >= 2 and NOTICE_ID.fullmatch(line)]
    for n, i in enumerate(starts):
        # Never read past this notice into the next one (whose type and date precede its ID).
        limit = starts[n + 1] - 2 if n + 1 < len(starts) else len(lines)
        end = next((j for j in range(i + 2, limit) if lines[j] in END_OF_SUMMARY), None)
        # "Jurisdiction" belongs to the details below the status, so the status was not recognised.
        if end is None or "Jurisdiction" in lines[i + 2:end]:
            raise ValueError(f"status not recognised for notice {lines[i]}")
        line = lines[i]
        notices.append({
            "notice_id": line,
            "type": lines[i - 2],
            "published_date": _iso(lines[i - 1]),
            "title": lines[i + 1],
            "summary": " ".join(lines[i + 2:end]),
            "status": lines[end],
        })
    if not notices:
        raise ValueError("no notices found")
    return notices


def parse_page(text: str) -> dict:
    return {"rate_card": _rate_card(text), "notices": _notices(text.splitlines())}
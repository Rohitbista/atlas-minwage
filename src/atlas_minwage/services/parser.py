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
    return {
        "amount": match.group(1),  # string, to avoid float rounding
        "currency": "AST",
        "unit": "hour",
        "effective_date": _iso(match.group(2)),
        "rule_id": _find(r"Rule ID\n(\S+)", text),
        "source_version": _find(r"Rule ID\n\S+\nSource version\n(\S+)", text),
    }


def _notices(lines: list[str]) -> list[dict]:
    notices = []
    for i, line in enumerate(lines):
        # Layout: type, date, ID, title, summary..., status
        if i < 2 or not NOTICE_ID.fullmatch(line):
            continue
        end = next((j for j in range(i + 2, len(lines)) if lines[j] in END_OF_SUMMARY), None)
        if end is None:
            raise ValueError(f"status not found for notice {line}")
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
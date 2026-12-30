"""Fetch each source, compare with its last snapshot, and report the result."""
import hashlib
import logging
import os
import threading
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from atlas_minwage.database.compliance_db import record_check
from atlas_minwage.services import evaluation, ingest, snapshots
from atlas_minwage.services.parser import parse_page
from atlas_minwage.database.snapshot_db import latest_snapshot, save_snapshot

logger = logging.getLogger("uvicorn.error")

SOURCES = {
    "federal": "https://asterian-federal-wage-site.vercel.app/",
    "bellwether": "https://bellwether-state-wage-site.vercel.app/",
}

# Stops a scheduled run and a manual run from overlapping.
_lock = threading.Lock()


def extract_text(html: str) -> str:
    """Keep only the visible text, so markup or script changes are ignored."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["head", "script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text("\n", strip=True)
    return "\n".join(" ".join(line.split()) for line in text.splitlines())


def fetch(url: str) -> str:
    replay = os.environ.get("ATLAS_REPLAY_DIR")
    if replay:  # read saved pages in place of the live sites
        source = next(name for name, address in SOURCES.items() if address == url)
        return (Path(replay) / f"{source}.html").read_text(encoding="utf-8")
    response = httpx.get(url, timeout=20, follow_redirects=True)
    response.raise_for_status()
    return response.text


def check_source(source: str, url: str) -> dict:
    try:
        html = fetch(url)
        text = extract_text(html)
        # An error or empty page must not replace a good snapshot.
        if "per hour" not in " ".join(text.lower().split()):
            raise ValueError("expected wage content is missing from the page")
    except (httpx.HTTPError, ValueError, OSError) as error:
        logger.error("[%s] check failed: %s", source, error)
        return {"source": source, "status": "failed", "error": str(error)}

    content_hash = hashlib.sha256(text.encode()).hexdigest()
    previous = latest_snapshot(source)

    if previous and previous["content_hash"] == content_hash:
        logger.info("[%s] remains unchanged", source)
        return {"source": source, "status": "unchanged"}

    try:
        data = parse_page(text)
    except ValueError as error:
        logger.error("[%s] could not parse page: %s", source, error)
        data = {"parse_error": str(error)}

    save_snapshot(source, url, content_hash, text, html, data)

    if previous is None:
        logger.info("[%s] first snapshot saved", source)
        return {"source": source, "status": "baseline"}

    diff = snapshots.diff_text(previous["text"], text)
    logger.info("[%s] CHANGE DETECTED\n%s", source, diff)
    return {"source": source, "status": "changed", "diff": diff}


def check_all_sources() -> list[dict]:
    with _lock:
        results = []
        for source, url in SOURCES.items():
            result = check_source(source, url)
            record_check(source, result.get("error"))
            results.append(result)
        # Run even when nothing changed: picks up unfinished work, rules that became
        # effective today, and sources that have gone stale.
        ingest.process_pending()
        evaluation.reevaluate_due()
        evaluation.run(trigger="scheduled")
        return results
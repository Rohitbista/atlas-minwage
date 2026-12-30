import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from atlas_minwage.database import compliance_db as cdb, db
from atlas_minwage.services import llm, monitor

from helpers import Sites


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Every test gets an empty database and cannot reach the network or Groq."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.delenv("ATLAS_REPLAY_DIR", raising=False)
    monkeypatch.setattr(llm, "GROQ_API_KEY", None)

    def no_network(*args, **kwargs):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(llm.httpx, "post", no_network)
    monkeypatch.setattr(monitor.httpx, "get", no_network)
    db.init_db()
    cdb.init_compliance_db()


@pytest.fixture
def sites(monkeypatch):
    fake = Sites()
    monkeypatch.setattr(monitor, "fetch", fake.fetch)
    return fake

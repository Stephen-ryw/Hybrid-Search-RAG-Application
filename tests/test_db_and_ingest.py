"""Tests for app/db.py (retry behaviour) and app/ingest.py (status, rollback, replacement)."""

import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

FAKE = sys.modules["app.db"].get_client()
APP = Path(__file__).resolve().parents[1] / "app"


def _load(alias, filename):
    spec = importlib.util.spec_from_file_location(alias, APP / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


real_db = _load("real_db", "db.py")
ing = _load("real_ingest", "ingest.py")


# ------------------------------------------------------------------ db.execute
class Flaky:
    def __init__(self, fails, exc):
        self.fails, self.exc, self.calls = fails, exc, 0

    def execute(self):
        self.calls += 1
        if self.calls <= self.fails:
            raise self.exc
        return "ok"


def test_execute_retries_transient_network_errors():
    b = Flaky(2, httpx.ConnectError("reset"))
    assert real_db.execute(b, base_delay=0) == "ok"
    assert b.calls == 3


def test_execute_gives_up_after_max_attempts():
    b = Flaky(99, httpx.ConnectError("reset"))
    with pytest.raises(httpx.ConnectError):
        real_db.execute(b, attempts=4, base_delay=0)
    assert b.calls == 4


def test_execute_does_not_retry_application_errors():
    b = Flaky(99, ValueError("bad query"))
    with pytest.raises(ValueError):
        real_db.execute(b, base_delay=0)
    assert b.calls == 1


# ------------------------------------------------------------------ is_junk
BIBLIOGRAPHY = (
    "[11] Tri Dao, Dan Fu. Flashattention: fast and memory-efficient attention. Advances in Neural Information Processing Systems, 35.\n"
    "[12] Jacob Devlin. BERT. Proceedings of the 2019 Conference on NAACL.\n"
    "[13] Edward Hu. LoRA. arXiv preprint arXiv:2106.09685, 2021.\n"
)
TOC = "A SELF-RAG Details . . . . . . . . . . . . 17\nA.1 Reflection Tokens. . . . . . . . . . . . . . 17\nB Experiments . . . . . . . . . . . . . . . . 20"
PROSE = (
    "LoRA freezes the pretrained weights and injects trainable low-rank matrices into each "
    "layer, which cuts the number of trainable parameters by several orders of magnitude."
)


def test_is_junk():
    assert ing.is_junk(BIBLIOGRAPHY)
    assert ing.is_junk(TOC)
    assert ing.is_junk("Preprint.")
    assert not ing.is_junk(PROSE)


# ------------------------------------------------------------------ ingest_pages
class FakeVector:
    def tolist(self):
        return [0.1, 0.2, 0.3]


class FakeEmbedder:
    def __init__(self, fail=False):
        self.fail = fail

    def embed(self, texts, batch_size=64):
        if self.fail:
            raise RuntimeError("embedding failed")
        return iter([FakeVector() for _ in texts])


@pytest.fixture(autouse=True)
def patch_pipeline(monkeypatch):
    monkeypatch.setattr(ing, "chunk_text", lambda text: [p for p in text.split("\n\n") if p])
    monkeypatch.setattr(ing, "get_embedder", lambda: FakeEmbedder())


PAGES = [(1, PROSE + "\n\n" + PROSE.replace("LoRA", "Adapters")), (2, BIBLIOGRAPHY)]


def test_ingest_pages_stores_ready_document_and_filters_junk():
    result = ing.ingest_pages("paper.pdf", "hash1", PAGES)
    assert result == "ingested 2 chunks"  # the bibliography page was dropped
    docs = FAKE.tables["documents"]
    assert len(docs) == 1 and docs[0]["status"] == "ready"
    chunks = FAKE.tables["chunks"]
    assert [c["chunk_index"] for c in chunks] == [0, 1]
    assert chunks[0]["metadata"] == {"source": "paper.pdf", "page": 1}
    assert chunks[0]["embedding"] == [0.1, 0.2, 0.3]


def test_ingest_pages_with_no_text_creates_nothing():
    assert ing.ingest_pages("empty.pdf", "h", [(1, "tiny")]) == "skipped (no text found)"
    assert FAKE.tables.get("documents", []) == []


def test_reingesting_a_changed_source_replaces_the_old_version():
    ing.ingest_pages("page.html", "hash-old", [(None, PROSE)])
    ing.ingest_pages("page.html", "hash-new", [(None, PROSE + " Updated.")])
    docs = FAKE.tables["documents"]
    assert [d["content_hash"] for d in docs] == ["hash-new"]
    assert len(FAKE.tables["chunks"]) == 1  # old chunks removed with the old document


def test_other_sources_are_untouched_by_replacement():
    ing.ingest_pages("a.html", "h1", [(None, PROSE)])
    ing.ingest_pages("b.html", "h2", [(None, PROSE)])
    assert sorted(d["source"] for d in FAKE.tables["documents"]) == ["a.html", "b.html"]


def test_failure_rolls_back_the_document(monkeypatch):
    monkeypatch.setattr(ing, "get_embedder", lambda: FakeEmbedder(fail=True))
    with pytest.raises(RuntimeError):
        ing.ingest_pages("paper.pdf", "h", [(None, PROSE)])
    assert FAKE.tables.get("documents", []) == []
    assert FAKE.tables.get("chunks", []) == []


def test_failed_replacement_keeps_the_old_version(monkeypatch):
    ing.ingest_pages("page.html", "hash-old", [(None, PROSE)])
    monkeypatch.setattr(ing, "get_embedder", lambda: FakeEmbedder(fail=True))
    with pytest.raises(RuntimeError):
        ing.ingest_pages("page.html", "hash-new", [(None, PROSE + " v2")])
    assert [d["content_hash"] for d in FAKE.tables["documents"]] == ["hash-old"]


# ------------------------------------------------------------------ already_ingested
def test_already_ingested_true_for_ready_document():
    FAKE.tables["documents"] = [{"id": 1, "content_hash": "h", "status": "ready"}]
    assert ing.already_ingested("h") is True


def test_already_ingested_cleans_up_half_finished_document():
    FAKE.tables["documents"] = [{"id": 1, "content_hash": "h", "status": "processing"}]
    assert ing.already_ingested("h") is False
    assert FAKE.tables["documents"] == []  # leftover removed so a retry can proceed


def test_already_ingested_false_for_unknown_hash():
    assert ing.already_ingested("nope") is False


# ------------------------------------------------------------------ stale cleanup
def test_cleanup_removes_only_old_unfinished_documents():
    old = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    new = datetime.now(timezone.utc).isoformat()
    FAKE.tables["documents"] = [
        {"id": 1, "status": "processing", "created_at": old},
        {"id": 2, "status": "processing", "created_at": new},
        {"id": 3, "status": "ready", "created_at": old},
    ]
    assert ing.cleanup_stale_documents(max_age_minutes=60) == 1
    assert sorted(d["id"] for d in FAKE.tables["documents"]) == [2, 3]

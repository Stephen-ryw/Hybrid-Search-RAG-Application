"""Shared test setup: environment, an in-memory fake Supabase, and light stubs for
heavy modules (embedding model, loaders, retrieval, ingestion)."""

import os
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.update(
    SUPABASE_URL="https://example.supabase.co",
    SUPABASE_SERVICE_KEY="service-key",
    OPENROUTER_API_KEY="or-key",
    ADMIN_KEY="test-admin-key-0123456789abcdef",
    LLM_MODEL="model-a:free",
    LLM_FALLBACKS="model-b:free",
    ENVIRONMENT="development",
    DAILY_LLM_BUDGET="3",
    RATE_LIMIT_PER_MIN="5",
    MAX_CONCURRENT_QUERIES="2",
    QUEUE_WAIT_S="0.2",
    CLIENT_IP_HEADER="",
    PUBLIC_AGENT_ENABLED="false",
    ALLOWED_ORIGINS="http://localhost:3000",
    LLM_TOTAL_TIMEOUT_S="90",
    LLM_TIMEOUT_S="45",
)


# ---------------------------------------------------------------------------
# Fake Supabase: a tiny in-memory table engine (insert/select/update/delete + filters)
# ---------------------------------------------------------------------------
class FakeBuilder:
    def __init__(self, client, table):
        self.client, self.table = client, table
        self.op, self.payload, self.filters = "select", None, []

    def select(self, *a, **k):
        self.op = "select"
        return self

    def insert(self, payload):
        self.op, self.payload = "insert", payload
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def delete(self):
        self.op = "delete"
        return self

    def eq(self, col, val):
        self.filters.append(("eq", col, val))
        return self

    def neq(self, col, val):
        self.filters.append(("neq", col, val))
        return self

    def in_(self, col, vals):
        self.filters.append(("in", col, vals))
        return self

    def lt(self, col, val):
        self.filters.append(("lt", col, val))
        return self

    def order(self, *a, **k):
        return self

    def limit(self, *a, **k):
        return self

    def _match(self, row):
        for op, col, val in self.filters:
            v = row.get(col)
            if op == "eq" and v != val:
                return False
            if op == "neq" and v == val:
                return False
            if op == "in" and v not in val:
                return False
            if op == "lt" and not (v is not None and v < val):
                return False
        return True

    def execute(self):
        rows = self.client.tables.setdefault(self.table, [])
        if self.op == "insert":
            items = self.payload if isinstance(self.payload, list) else [self.payload]
            out = []
            for item in items:
                row = dict(item)
                row.setdefault("id", self.client.next_id())
                if self.table == "documents":
                    row.setdefault("status", "ready")
                    row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
                rows.append(row)
                out.append(row)
            return SimpleNamespace(data=out, count=None)
        matched = [r for r in rows if self._match(r)]
        if self.op == "update":
            for r in matched:
                r.update(self.payload)
            return SimpleNamespace(data=matched, count=None)
        if self.op == "delete":
            for r in matched:
                rows.remove(r)
            # cascade: deleting a document removes its chunks
            if self.table == "documents":
                gone = {r["id"] for r in matched}
                chunks = self.client.tables.get("chunks", [])
                chunks[:] = [c for c in chunks if c.get("document_id") not in gone]
            return SimpleNamespace(data=matched, count=None)
        return SimpleNamespace(data=[dict(r) for r in matched], count=len(matched))


class FakeRpc:
    def __init__(self, client, name, params):
        self.client, self.name, self.params = client, name, params

    def execute(self):
        if self.name == "bump_llm_usage":
            today = datetime.now(timezone.utc).date().isoformat()
            rows = self.client.tables.setdefault("llm_usage", [])
            for r in rows:
                if r["day"] == today:
                    r["calls"] += 1
                    return SimpleNamespace(data=r["calls"])
            rows.append({"day": today, "calls": 1})
            return SimpleNamespace(data=1)
        raise AssertionError(f"unexpected rpc {self.name}")


class FakeClient:
    def __init__(self):
        self.tables: dict[str, list] = {}
        self._n = 0

    def next_id(self):
        self._n += 1
        return self._n

    def reset(self):
        self.tables.clear()

    def table(self, name):
        return FakeBuilder(self, name)

    def rpc(self, name, params):
        return FakeRpc(self, name, params)


FAKE = FakeClient()


def _install(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


import app  # noqa: E402,F401  (real package, so submodules can be stubbed below)

_install("app.db", get_client=lambda: FAKE, execute=lambda b, **k: b.execute())
_install("app.embedding", get_embedder=lambda: object())
_install(
    "app.loaders",
    SUPPORTED={".pdf", ".txt"},
    load_file=lambda p: [(None, "text")],
    load_source=lambda u: [(None, "text")],
)

RETRIEVAL = _install("app.retrieval", ROWS=[])
RETRIEVAL.retrieve = lambda *a, **k: list(RETRIEVAL.ROWS)

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def clean_fake_db():
    FAKE.reset()
    RETRIEVAL.ROWS = []
    yield
    FAKE.reset()

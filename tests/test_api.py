"""API behaviour tests. Heavy modules are stubbed; main.py itself is the real file."""

import importlib.util
import sys
import time
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

FAKE = sys.modules["app.db"].get_client()
ADMIN = {"X-Admin-Key": "test-admin-key-0123456789abcdef"}


class LLMUnavailable(RuntimeError):
    pass


GEN = types.ModuleType("app.generate")
GEN.LLMUnavailable = LLMUnavailable
GEN.calls = 0
GEN._answer = lambda q, k=5: {"answer": f"answer to {q}", "sources": [], "model": "m"}
GEN.answer = lambda q, k=5: GEN._answer(q, k)  # main.py binds this once; tests swap _answer
GEN.llm_calls_today = lambda: GEN.calls


def _default_stream(q, k=5):
    yield {"type": "sources", "sources": [{"n": 1, "source": "a", "page": 1}]}
    yield {"type": "token", "text": "hello"}
    yield {"type": "done", "model": "m"}


GEN._stream = _default_stream
GEN.stream_answer = lambda q, k=5: GEN._stream(q, k)
sys.modules["app.generate"] = GEN

INGEST = types.ModuleType("app.ingest")
INGEST.fail = False
INGEST.seen_path_exists = None
INGEST.cleanup_stale_documents = lambda: 0


def _ingest_url(url):
    if INGEST.fail:
        raise RuntimeError("boom")
    return "ingested 3 chunks"


def _ingest_file(path):
    INGEST.seen_path_exists = path.exists()
    INGEST.seen_path = path
    return "ingested 1 chunks"


INGEST.ingest_url = _ingest_url
INGEST.ingest_file = _ingest_file
sys.modules["app.ingest"] = INGEST

AGENT = types.ModuleType("app.agent")
AGENT.run = lambda q: {"answer": "agent answer", "sources": [], "model": "m"}
sys.modules["app.agent"] = AGENT

from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402


@pytest.fixture
def client():
    main.rate_limiter._hits.clear()
    main._auth_failures._hits.clear()
    main._leases._leases.clear()
    GEN.calls = 0
    GEN._answer = lambda q, k=5: {"answer": f"answer to {q}", "sources": [], "model": "m"}
    GEN._stream = _default_stream
    INGEST.fail = False
    with TestClient(main.app, raise_server_exceptions=False) as c:
        yield c


# ---------------------------------------------------------------- basics
def test_health_and_headers(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert r.headers["x-request-id"]
    assert r.headers["x-content-type-options"] == "nosniff"


def test_request_id_is_echoed(client):
    r = client.get("/health", headers={"X-Request-ID": "abc123"})
    assert r.headers["x-request-id"] == "abc123"


def test_ready_ok(client):
    assert client.get("/ready").json() == {"status": "ready"}


def test_docs_available_in_development(client):
    assert client.get("/docs").status_code == 200


def test_sources_lists_only_ready_documents(client):
    FAKE.tables["documents"] = [
        {"id": 1, "source": "a", "status": "ready", "created_at": "x"},
        {"id": 2, "source": "b", "status": "processing", "created_at": "x"},
    ]
    r = client.get("/sources")
    assert r.status_code == 200
    assert r.json()["count"] == 1
    assert r.json()["sources"][0]["source"] == "a"


# ---------------------------------------------------------------- /query
def test_query_plain(client):
    r = client.post("/query", json={"question": "What is LoRA?"})
    assert r.status_code == 200
    assert r.json()["answer"] == "answer to What is LoRA?"


@pytest.mark.parametrize("question", ["hi", "   ", "x" * 1001])
def test_query_validation(client, question):
    assert client.post("/query", json={"question": question}).status_code == 422


def test_query_rate_limit(client):
    for _ in range(5):
        assert client.post("/query", json={"question": "What is LoRA?"}).status_code == 200
    r = client.post("/query", json={"question": "What is LoRA?"})
    assert r.status_code == 429
    assert r.headers["retry-after"]


def test_daily_budget_blocks_queries(client):
    GEN.calls = 3
    r = client.post("/query", json={"question": "What is LoRA?"})
    assert r.status_code == 503
    assert "daily limit" in r.json()["detail"]
    assert r.headers["retry-after"] == "3600"


def test_llm_unavailable_is_503_not_200(client):
    def boom(q, k=5):
        raise LLMUnavailable("down")

    GEN._answer = boom
    r = client.post("/query", json={"question": "What is LoRA?"})
    assert r.status_code == 503
    assert r.headers["retry-after"] == "30"


def test_unexpected_error_hides_internals(client):
    def boom(q, k=5):
        raise RuntimeError("secret database password")

    GEN._answer = boom
    r = client.post("/query", json={"question": "What is LoRA?"})
    assert r.status_code == 500
    assert "secret" not in r.text


def test_stream_returns_sse_and_releases_lease(client):
    r = client.post("/query", json={"question": "What is LoRA?", "stream": True})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    lines = [l for l in r.text.split("\n") if l]
    assert all(l.startswith("data: ") for l in lines)
    assert '"type": "done"' in lines[-1]
    assert main._leases._leases == {}


def test_lease_released_after_normal_request(client):
    client.post("/query", json={"question": "What is LoRA?"})
    assert main._leases._leases == {}


def test_lease_released_after_error(client):
    def boom(q, k=5):
        raise RuntimeError("x")

    GEN._answer = boom
    client.post("/query", json={"question": "What is LoRA?"})
    assert main._leases._leases == {}


def test_busy_server_returns_503(client):
    held = [main._leases.acquire(0), main._leases.acquire(0)]
    assert all(held)
    try:
        r = client.post("/query", json={"question": "What is LoRA?"})
        assert r.status_code == 503
        assert r.headers["retry-after"] == "5"
    finally:
        for t in held:
            main._leases.release(t)


# ---------------------------------------------------------------- agent mode
def test_agent_mode_requires_admin(client):
    assert client.post("/query", json={"question": "What is LoRA?", "mode": "agent"}).status_code == 403
    bad = client.post(
        "/query",
        json={"question": "What is LoRA?", "mode": "agent"},
        headers={"X-Admin-Key": "wrong"},
    )
    assert bad.status_code == 403
    ok = client.post(
        "/query", json={"question": "What is LoRA?", "mode": "agent"}, headers=ADMIN
    )
    assert ok.status_code == 200 and ok.json()["answer"] == "agent answer"


# ---------------------------------------------------------------- admin auth
def test_admin_requires_key(client):
    assert client.post("/admin/ingest/url", json={"url": "https://e.com"}).status_code == 401
    assert (
        client.post(
            "/admin/ingest/url", json={"url": "https://e.com"}, headers={"X-Admin-Key": "nope"}
        ).status_code
        == 401
    )


def test_admin_bruteforce_lockout(client):
    for _ in range(10):
        r = client.get("/admin/jobs/aaaaaaaaaaaa", headers={"X-Admin-Key": "guess"})
        assert r.status_code == 401
    locked = client.get("/admin/jobs/aaaaaaaaaaaa", headers={"X-Admin-Key": "guess"})
    assert locked.status_code == 429
    # even the right key is refused from a locked-out address
    assert client.get("/admin/jobs/aaaaaaaaaaaa", headers=ADMIN).status_code == 429


# ---------------------------------------------------------------- admin jobs
def test_ingest_url_job_done(client):
    r = client.post("/admin/ingest/url", json={"url": "https://example.com/p"}, headers=ADMIN)
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    job = client.get(f"/admin/jobs/{job_id}", headers=ADMIN).json()
    assert job["status"] == "done"
    assert job["result"] == "ingested 3 chunks"
    assert main._pending == 0


def test_ingest_url_job_failure_is_recorded(client):
    INGEST.fail = True
    job_id = client.post(
        "/admin/ingest/url", json={"url": "https://example.com/p"}, headers=ADMIN
    ).json()["job_id"]
    job = client.get(f"/admin/jobs/{job_id}", headers=ADMIN).json()
    assert job["status"] == "failed"
    assert "boom" in job["error"]
    assert main._pending == 0


def test_ingest_url_rejects_non_http(client):
    r = client.post("/admin/ingest/url", json={"url": "file:///etc/passwd"}, headers=ADMIN)
    assert r.status_code == 422


def test_upload_rejects_unsupported_type(client):
    r = client.post(
        "/admin/ingest/file", files={"file": ("evil.exe", b"abc")}, headers=ADMIN
    )
    assert r.status_code == 415


def test_upload_rejects_large_file(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_UPLOAD", 10)
    r = client.post(
        "/admin/ingest/file", files={"file": ("a.txt", b"x" * 50)}, headers=ADMIN
    )
    assert r.status_code == 413


def test_upload_ingests_and_cleans_temp_file(client):
    r = client.post(
        "/admin/ingest/file", files={"file": ("../../a.txt", b"hello")}, headers=ADMIN
    )
    assert r.status_code == 202
    assert INGEST.seen_path_exists is True
    assert INGEST.seen_path.name == "a.txt"  # path traversal stripped
    assert not INGEST.seen_path.exists()  # temp file removed afterwards


def test_job_id_format_and_unknown_job(client):
    assert client.get("/admin/jobs/not-valid", headers=ADMIN).status_code == 422
    assert client.get("/admin/jobs/aaaaaaaaaaaa", headers=ADMIN).status_code == 404


def test_too_many_pending_jobs(client, monkeypatch):
    monkeypatch.setattr(main, "_pending", main.MAX_PENDING_JOBS)
    r = client.post("/admin/ingest/url", json={"url": "https://e.com"}, headers=ADMIN)
    assert r.status_code == 429


def test_delete_document(client):
    FAKE.tables["documents"] = [
        {"id": 1, "source": "a", "status": "ready"},
        {"id": 2, "source": "b", "status": "ready"},
    ]
    r = client.delete("/admin/documents", params={"source": "a"}, headers=ADMIN)
    assert r.json() == {"deleted": 1}
    assert [d["source"] for d in FAKE.tables["documents"]] == ["b"]
    assert client.delete("/admin/documents", headers=ADMIN).status_code == 422


# ---------------------------------------------------------------- primitives
def test_sliding_window_limiter():
    lim = main.SlidingWindowLimiter(limit=2, window_s=60)
    assert lim.check("a") and lim.check("a")
    assert not lim.check("a")
    assert lim.blocked("a")
    assert lim.check("b")  # other keys are independent
    assert not lim.blocked("never-seen")


def test_sliding_window_expires():
    lim = main.SlidingWindowLimiter(limit=1, window_s=0.05)
    assert lim.check("a")
    assert not lim.check("a")
    time.sleep(0.08)
    assert lim.check("a")


def test_sliding_window_prunes_idle_keys():
    lim = main.SlidingWindowLimiter(limit=1, window_s=0.01, max_keys=5)
    for i in range(5):
        lim.check(f"k{i}")
    time.sleep(0.03)
    lim.check("fresh")  # pushes past max_keys and triggers pruning
    lim.check("fresh2")
    assert len(lim._hits) <= 3


def test_lease_limiter_expires_leaked_leases():
    lim = main.LeaseLimiter(capacity=1, lease_s=0.05)
    assert lim.acquire(0) is not None
    assert lim.acquire(0) is None  # full
    time.sleep(0.08)
    assert lim.acquire(0) is not None  # the leaked lease expired


def test_client_ip_ignores_forged_headers_by_default():
    req = SimpleNamespace(
        headers={"x-forwarded-for": "6.6.6.6", "fly-client-ip": "7.7.7.7"},
        client=SimpleNamespace(host="9.9.9.9"),
    )
    assert main.client_ip(req) == "9.9.9.9"


def test_client_ip_trusts_only_the_configured_header(monkeypatch):
    monkeypatch.setattr(main.s, "client_ip_header", "x-forwarded-for")
    req = SimpleNamespace(
        headers={"x-forwarded-for": "6.6.6.6, 1.2.3.4"},
        client=SimpleNamespace(host="9.9.9.9"),
    )
    assert main.client_ip(req) == "1.2.3.4"  # forged first entry is ignored
    monkeypatch.setattr(main.s, "client_ip_header", "fly-client-ip")
    req = SimpleNamespace(headers={"fly-client-ip": "1.2.3.4"}, client=None)
    assert main.client_ip(req) == "1.2.3.4"


# ---------------------------------------------------------------- smoke script
def _load_smoke():
    path = Path(__file__).resolve().parents[1] / "scripts" / "smoke_test.py"
    spec = importlib.util.spec_from_file_location("smoke_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _smoke_answers(q, k=5):
    if "pizza" in q:
        return {"answer": "I don't know based on the provided documents.", "sources": [], "model": "m"}
    return {"answer": "LoRA trains small matrices [1].", "sources": [{"n": 1, "source": "a", "page": 1}], "model": "m"}


def test_smoke_script_passes_against_a_healthy_app(client, capsys):
    FAKE.tables["documents"] = [{"id": 1, "source": "a", "status": "ready", "created_at": "x"}]
    GEN._answer = _smoke_answers
    assert _load_smoke().run(client, production=False, strict=True) == 0


def test_smoke_script_flags_docs_exposed_in_production(client, capsys):
    FAKE.tables["documents"] = [{"id": 1, "source": "a", "status": "ready", "created_at": "x"}]
    GEN._answer = _smoke_answers
    assert _load_smoke().run(client, production=True, strict=True) == 1  # /docs is open in dev
    assert "FAIL  /docs is hidden in production" in capsys.readouterr().out


def test_smoke_script_warns_but_passes_when_llm_is_down(client, capsys):
    FAKE.tables["documents"] = [{"id": 1, "source": "a", "status": "ready", "created_at": "x"}]

    def down(q, k=5):
        raise LLMUnavailable("down")

    GEN._answer = down
    assert _load_smoke().run(client, production=False, strict=False) == 0
    assert "WARN" in capsys.readouterr().out
    GEN._answer = down
    main._leases._leases.clear()
    main.rate_limiter._hits.clear()
    assert _load_smoke().run(client, production=False, strict=True) == 1


def test_smoke_script_fails_when_database_is_empty(client):
    GEN._answer = _smoke_answers
    assert _load_smoke().run(client, strict=True) == 1  # /sources has no documents


# ---------------------------------------------------------------- CORS (the browser frontend depends on this)
def test_cors_allows_only_the_configured_origin(client):
    ok = client.get("/health", headers={"Origin": "http://localhost:3000"})
    assert ok.headers["access-control-allow-origin"] == "http://localhost:3000"
    bad = client.get("/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in bad.headers


def test_cors_preflight_for_the_chat_request(client):
    r = client.options(
        "/query",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert r.status_code == 200
    assert "POST" in r.headers["access-control-allow-methods"]
    assert "content-type" in r.headers["access-control-allow-headers"].lower()


def test_cors_headers_are_present_on_streamed_responses(client):
    r = client.post(
        "/query",
        json={"question": "What is LoRA?", "stream": True},
        headers={"Origin": "http://localhost:3000"},
    )
    assert r.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_cors_exposes_retry_after_so_the_ui_can_show_the_wait(client):
    r = client.get("/health", headers={"Origin": "http://localhost:3000"})
    exposed = r.headers.get("access-control-expose-headers", "").lower()
    assert "retry-after" in exposed and "x-request-id" in exposed

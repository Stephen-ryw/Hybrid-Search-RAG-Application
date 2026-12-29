"""FastAPI backend for the AI Research Assistant.

Run with ONE worker (the embedding model is memory-heavy and the rate limiter is per-process):
    uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1

Public:  GET /health, /ready, /sources      POST /query
Admin (X-Admin-Key header):
         POST /admin/ingest/url, /admin/ingest/file
         GET  /admin/jobs/{job_id}
         DELETE /admin/documents?source=...
"""

import json
import logging
import secrets
import shutil
import tempfile
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    HTTPException,
    Query,
    Request,
    Security,
    UploadFile,
)
from fastapi import Path as PathParam
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict, Field

from app.config import get_settings
from app.db import execute, get_client
from app.embedding import get_embedder
from app.generate import LLMUnavailable, answer, llm_calls_today, stream_answer
from app.ingest import cleanup_stale_documents, ingest_file, ingest_url
from app.loaders import SUPPORTED

s = get_settings()
MAX_UPLOAD = 20 * 1024 * 1024  # 20 MB
MAX_PENDING_JOBS = 5

# ---------------------------------------------------------------------------
# Logging: one JSON object per line, with a request id, never document text
# ---------------------------------------------------------------------------
request_id_var: ContextVar[str] = ContextVar("request_id", default="-")


class JsonFormatter(logging.Formatter):
    def format(self, record):
        payload = {
            "ts": self.formatTime(record),
            "level": record.levelname,
            "msg": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        payload.update(getattr(record, "fields", {}))
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload)


log = logging.getLogger("rag")
if not any(isinstance(h.formatter, JsonFormatter) for h in log.handlers):
    _handler = logging.StreamHandler()
    _handler.setFormatter(JsonFormatter())
    log.addHandler(_handler)
log.setLevel(logging.INFO)
log.propagate = False


# ---------------------------------------------------------------------------
# Protection primitives
# ---------------------------------------------------------------------------
class SlidingWindowLimiter:
    """Thread-safe, per-key sliding window. In-memory: valid for a single process."""

    def __init__(self, limit: int, window_s: float = 60.0, max_keys: int = 10_000):
        self.limit = limit
        self.window_s = window_s
        self.max_keys = max_keys
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _trim(self, key: str, now: float) -> deque | None:
        window = self._hits.get(key)
        if window is None:
            return None
        while window and now - window[0] > self.window_s:
            window.popleft()
        return window

    def _prune(self, now: float) -> None:
        if len(self._hits) <= self.max_keys:
            return
        stale = [k for k, w in self._hits.items() if not w or now - w[-1] > self.window_s]
        for k in stale:
            del self._hits[k]

    def check(self, key: str, cost: int = 1) -> bool:
        """Consume `cost` units if available. Returns False when the limit is reached."""
        now = time.monotonic()
        with self._lock:
            window = self._trim(key, now)
            if window is None:
                window = self._hits[key]
            if len(window) + cost > self.limit:
                return False
            window.extend([now] * cost)
            self._prune(now)
            return True

    def blocked(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            window = self._trim(key, now)
            return window is not None and len(window) >= self.limit


class LeaseLimiter:
    """Caps concurrent work. Leases expire on their own, so a dropped client can never
    leak a slot permanently (unlike a plain semaphore)."""

    def __init__(self, capacity: int, lease_s: float):
        self._capacity = capacity
        self._lease_s = lease_s
        self._leases: dict[str, float] = {}
        self._cond = threading.Condition()

    def acquire(self, wait_s: float) -> str | None:
        deadline = time.monotonic() + wait_s
        with self._cond:
            while True:
                now = time.monotonic()
                for token in [t for t, exp in self._leases.items() if exp <= now]:
                    del self._leases[token]
                if len(self._leases) < self._capacity:
                    token = uuid.uuid4().hex
                    self._leases[token] = now + self._lease_s
                    return token
                remaining = deadline - now
                if remaining <= 0:
                    return None
                self._cond.wait(min(remaining, 1.0))

    def release(self, token: str | None) -> None:
        if token is None:
            return
        with self._cond:
            self._leases.pop(token, None)
            self._cond.notify()


rate_limiter = SlidingWindowLimiter(limit=s.rate_limit_per_min, window_s=60)
_auth_failures = SlidingWindowLimiter(limit=10, window_s=600)
_leases = LeaseLimiter(s.max_concurrent_queries, lease_s=s.llm_total_timeout_s + 60)

admin_header = APIKeyHeader(name="X-Admin-Key", auto_error=False)


def client_ip(request: Request) -> str:
    """Client address. Only trusts a proxy header if CLIENT_IP_HEADER is configured.

    The last entry is used: a trusted proxy appends the address it saw, while anything
    before it can be forged by the client.
    """
    header = s.client_ip_header.strip().lower()
    if header:
        value = request.headers.get(header)
        if value:
            return value.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def admin_key_valid(key: str | None) -> bool:
    return bool(key) and secrets.compare_digest(key.encode(), s.admin_key.encode())


def require_admin(request: Request, key: str | None = Security(admin_header)) -> None:
    ip = client_ip(request)
    if _auth_failures.blocked(ip):
        raise HTTPException(
            status_code=429,
            detail="Too many failed attempts. Try again later.",
            headers={"Retry-After": "600"},
        )
    if not admin_key_valid(key):
        _auth_failures.check(ip)
        raise HTTPException(status_code=401, detail="Invalid or missing admin key")


def public_rate_limit(request: Request) -> None:
    if not rate_limiter.check(client_ip(request)):
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Please slow down.",
            headers={"Retry-After": "30"},
        )


def acquire_lease() -> str:
    token = _leases.acquire(s.queue_wait_s)
    if token is None:
        raise HTTPException(
            status_code=503,
            detail="The server is busy. Please try again in a moment.",
            headers={"Retry-After": "5"},
        )
    return token


# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    get_embedder()  # load the model before serving traffic
    try:
        removed = cleanup_stale_documents()
        execute(
            get_client()
            .table("ingest_jobs")
            .update({"status": "failed", "error": "interrupted by restart"})
            .in_("status", ["queued", "running"])
        )
        log.info("startup cleanup done", extra={"fields": {"stale_documents": removed}})
    except Exception:
        log.exception("startup cleanup failed")
    log.info("startup complete")
    yield


is_prod = s.environment.lower() == "production"
app = FastAPI(
    title="AI Research Assistant API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None if is_prod else "/docs",
    redoc_url=None if is_prod else "/redoc",
    openapi_url=None if is_prod else "/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in s.allowed_origins.split(",") if o.strip()],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type", "X-Admin-Key"],
    expose_headers=["X-Request-ID", "Retry-After"],
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    rid = (request.headers.get("x-request-id") or uuid.uuid4().hex[:16])[:64]
    token = request_id_var.set(rid)
    start = time.perf_counter()
    try:
        try:
            response = await call_next(request)
        except Exception:
            log.exception("unhandled error")
            response = JSONResponse(
                status_code=500,
                content={"detail": "Internal server error", "request_id": rid},
            )
        response.headers["X-Request-ID"] = rid
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if is_prod:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        log.info(
            "request",
            extra={
                "fields": {
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "ms": round((time.perf_counter() - start) * 1000),
                }
            },
        )
        return response
    finally:
        request_id_var.reset(token)


# ---------------------------------------------------------------------------
# Public endpoints
# ---------------------------------------------------------------------------
class QueryRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    question: str = Field(min_length=3, max_length=1000)
    k: int = Field(default=5, ge=1, le=10)
    mode: Literal["plain", "agent"] = "plain"
    stream: bool = False


@app.get("/health")
async def health():
    """Liveness only. Runs on the event loop, so it stays responsive under load."""
    return {"status": "ok"}


@app.get("/ready")
def ready():
    try:
        execute(get_client().table("documents").select("id").limit(1))
    except Exception:
        log.exception("readiness check failed")
        raise HTTPException(status_code=503, detail="Database unavailable")
    return {"status": "ready"}


@app.get("/sources", dependencies=[Depends(public_rate_limit)])
def sources():
    rows = execute(
        get_client()
        .table("documents")
        .select("source, created_at")
        .eq("status", "ready")
        .order("source")
    ).data
    return {"count": len(rows), "sources": rows}


def _guarded_stream(question: str, k: int, lease: str):
    try:
        for event in stream_answer(question, k=k):
            yield f"data: {json.dumps(event)}\n\n"
    finally:
        _leases.release(lease)


@app.post("/query")
def query(
    req: QueryRequest, request: Request, key: str | None = Security(admin_header)
):
    ip = client_ip(request)

    if req.mode == "agent" and not s.public_agent_enabled:
        if _auth_failures.blocked(ip):
            raise HTTPException(status_code=429, detail="Too many failed attempts.")
        if not admin_key_valid(key):
            if key:
                _auth_failures.check(ip)
            raise HTTPException(status_code=403, detail="Agent mode is not available.")

    cost = 3 if req.mode == "agent" else 1
    if not rate_limiter.check(ip, cost=cost):
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Please slow down.",
            headers={"Retry-After": "30"},
        )

    if llm_calls_today() >= s.daily_llm_budget:
        raise HTTPException(
            status_code=503,
            detail="The demo has reached its daily limit. Please try again tomorrow.",
            headers={"Retry-After": "3600"},
        )

    lease = acquire_lease()

    if req.stream and req.mode == "plain":
        return StreamingResponse(
            _guarded_stream(req.question, req.k, lease),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    try:
        if req.mode == "agent":
            from app.agent import run as run_agent  # imported lazily

            state = run_agent(req.question)
            return {
                "answer": state["answer"],
                "sources": state.get("sources", []),
                "model": state.get("model"),
            }
        return answer(req.question, k=req.k)
    except LLMUnavailable:
        raise HTTPException(
            status_code=503,
            detail="The language model is temporarily unavailable. Please try again shortly.",
            headers={"Retry-After": "30"},
        )
    except Exception:
        log.exception("query failed")
        raise HTTPException(
            status_code=500, detail="Something went wrong answering that question."
        )
    finally:
        _leases.release(lease)


# ---------------------------------------------------------------------------
# Admin endpoints: background ingestion with persisted job status
# ---------------------------------------------------------------------------
_pending = 0
_pending_lock = threading.Lock()
_ingest_lock = threading.Lock()  # ingestion is CPU/memory heavy: one job at a time


def _reserve_job_slot() -> None:
    global _pending
    with _pending_lock:
        if _pending >= MAX_PENDING_JOBS:
            raise HTTPException(
                status_code=429, detail="Too many ingestion jobs are queued."
            )
        _pending += 1


def _release_job_slot() -> None:
    global _pending
    with _pending_lock:
        _pending = max(0, _pending - 1)


def _update_job(job_id: str, **fields) -> None:
    fields["updated_at"] = datetime.now(timezone.utc).isoformat()
    try:
        execute(get_client().table("ingest_jobs").update(fields).eq("id", job_id))
    except Exception:
        log.exception("could not update job %s", job_id)


def _run_job(job_id: str, fn, target, cleanup: Path | None) -> None:
    try:
        with _ingest_lock:
            _update_job(job_id, status="running")
            result = fn(target)
        _update_job(job_id, status="done", result=str(result)[:500])
    except Exception as e:
        log.exception("ingest job failed")
        _update_job(job_id, status="failed", error=str(e)[:300])
    finally:
        _release_job_slot()
        if cleanup:
            shutil.rmtree(cleanup, ignore_errors=True)


def _submit_job(tasks: BackgroundTasks, label: str, fn, target, cleanup=None) -> str:
    _reserve_job_slot()
    job_id = uuid.uuid4().hex[:12]
    try:
        execute(
            get_client()
            .table("ingest_jobs")
            .insert({"id": job_id, "target": label, "status": "queued"})
        )
    except Exception:
        _release_job_slot()
        log.exception("could not create ingest job")
        raise HTTPException(
            status_code=503, detail="Could not queue the job. Please try again."
        )
    tasks.add_task(_run_job, job_id, fn, target, cleanup)
    return job_id


class IngestUrlRequest(BaseModel):
    url: str = Field(pattern=r"^https?://", max_length=2000)


@app.post("/admin/ingest/url", dependencies=[Depends(require_admin)], status_code=202)
def admin_ingest_url(req: IngestUrlRequest, tasks: BackgroundTasks):
    return {"job_id": _submit_job(tasks, req.url, ingest_url, req.url)}


@app.post("/admin/ingest/file", dependencies=[Depends(require_admin)], status_code=202)
def admin_ingest_file(tasks: BackgroundTasks, file: UploadFile = File(...)):
    name = Path(file.filename or "").name
    if Path(name).suffix.lower() not in SUPPORTED:
        raise HTTPException(
            status_code=415, detail=f"Unsupported type. Allowed: {sorted(SUPPORTED)}"
        )
    data = file.file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="File too large (max 20 MB)")

    tmp = Path(tempfile.mkdtemp())
    path = tmp / name
    path.write_bytes(data)
    try:
        job_id = _submit_job(tasks, name, ingest_file, path, cleanup=tmp)
    except HTTPException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return {"job_id": job_id}


@app.get("/admin/jobs/{job_id}", dependencies=[Depends(require_admin)])
def job_status(job_id: str = PathParam(pattern=r"^[0-9a-f]{12}$")):
    rows = execute(
        get_client().table("ingest_jobs").select("*").eq("id", job_id)
    ).data
    if not rows:
        raise HTTPException(status_code=404, detail="Unknown job")
    return rows[0]


@app.delete("/admin/documents", dependencies=[Depends(require_admin)])
def delete_document(source: str = Query(min_length=1, max_length=2000)):
    res = execute(get_client().table("documents").delete().eq("source", source))
    return {"deleted": len(res.data or [])}

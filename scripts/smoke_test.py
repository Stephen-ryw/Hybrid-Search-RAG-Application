"""Post-deploy smoke test.

    uv run python scripts/smoke_test.py https://YOUR-APP.fly.dev --production

Hard checks (always enforced): health, readiness, sources, admin lock, docs hidden (with
--production). Checks that depend on the LLM provider (answers, streaming, refusal) are
reported as WARN when the provider is down, unless --strict is given.
Exit code 1 means a hard check failed.
"""

import argparse
import json
import sys

import httpx

IN_SCOPE = "What problem does LoRA solve?"
OUT_OF_SCOPE = "What is the best pizza topping?"


class Report:
    def __init__(self, strict: bool):
        self.strict, self.hard_failures, self.warnings = strict, 0, 0

    def ok(self, name):
        print(f"PASS  {name}")

    def fail(self, name, detail=""):
        self.hard_failures += 1
        print(f"FAIL  {name}  {detail}")

    def soft(self, name, detail=""):
        if self.strict:
            self.fail(name, detail)
        else:
            self.warnings += 1
            print(f"WARN  {name}  {detail}")

    def check(self, name, condition, detail="", soft=False):
        if condition:
            self.ok(name)
        elif soft:
            self.soft(name, detail)
        else:
            self.fail(name, detail)


def run(client, production: bool = False, strict: bool = False) -> int:
    r = Report(strict)

    resp = client.get("/health")
    r.check("GET /health", resp.status_code == 200 and resp.json().get("status") == "ok", resp.text[:80])
    r.check("response has X-Request-ID", bool(resp.headers.get("x-request-id")))
    r.check("response has nosniff header", resp.headers.get("x-content-type-options") == "nosniff")

    resp = client.get("/ready")
    r.check("GET /ready (database reachable)", resp.status_code == 200, f"{resp.status_code} {resp.text[:80]}")

    resp = client.get("/sources")
    count = resp.json().get("count", 0) if resp.status_code == 200 else 0
    r.check("GET /sources lists documents", resp.status_code == 200 and count > 0, f"count={count}")

    resp = client.post("/admin/ingest/url", json={"url": "https://example.com"})
    r.check("admin endpoint rejects requests without a key", resp.status_code == 401, str(resp.status_code))

    resp = client.post("/query", json={"question": IN_SCOPE, "mode": "agent"})
    r.check("agent mode is not public", resp.status_code == 403, str(resp.status_code))

    if production:
        for path in ("/docs", "/openapi.json"):
            r.check(f"{path} is hidden in production", client.get(path).status_code == 404)

    resp = client.post("/query", json={"question": IN_SCOPE})
    if resp.status_code == 200:
        body = resp.json()
        r.check("answers an in-scope question", bool(body.get("answer")), "empty answer", soft=True)
        r.check("answer has citations", bool(body.get("sources")), "no sources", soft=True)
    else:
        r.soft("answers an in-scope question", f"HTTP {resp.status_code} {resp.text[:80]}")

    resp = client.post("/query", json={"question": OUT_OF_SCOPE})
    if resp.status_code == 200:
        body = resp.json()
        refused = "don't know" in body.get("answer", "").lower() and not body.get("sources")
        r.check("refuses an out-of-scope question", refused, body.get("answer", "")[:80], soft=True)
    else:
        r.soft("refuses an out-of-scope question", f"HTTP {resp.status_code}")

    resp = client.post("/query", json={"question": IN_SCOPE, "stream": True})
    if resp.status_code == 200:
        events = [json.loads(l[6:]) for l in resp.text.split("\n") if l.startswith("data: ")]
        ends_cleanly = bool(events) and events[-1].get("type") == "done"
        has_error = any(e.get("type") == "error" for e in events)
        r.check("streaming ends with a done event", ends_cleanly, "stream did not finish", soft=True)
        r.check("streaming has no error event", not has_error, "error event in stream", soft=True)
    else:
        r.soft("streaming works", f"HTTP {resp.status_code}")

    print(f"\n{r.hard_failures} failed, {r.warnings} warnings")
    return 1 if r.hard_failures else 0


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("base_url")
    parser.add_argument("--production", action="store_true", help="also check /docs is hidden")
    parser.add_argument("--strict", action="store_true", help="treat LLM-dependent warnings as failures")
    args = parser.parse_args()
    with httpx.Client(base_url=args.base_url.rstrip("/"), timeout=120) as client:
        sys.exit(run(client, production=args.production, strict=args.strict))


if __name__ == "__main__":
    main()

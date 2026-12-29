import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, fetchSources, formatWait, streamQuery, type StreamHandlers } from "@/lib/api";
import { jsonResponse, sse, streamResponse } from "./helpers";

function handlers() {
  const calls = { sources: [] as unknown[], tokens: [] as string[], errors: [] as string[], done: 0 };
  const h: StreamHandlers = {
    onSources: (s) => calls.sources.push(s),
    onToken: (t) => calls.tokens.push(t),
    onError: (m) => calls.errors.push(m),
    onDone: () => calls.done++,
  };
  return { h, calls };
}

const signal = () => new AbortController().signal;

afterEach(() => vi.unstubAllGlobals());

describe("streamQuery", () => {
  it("delivers sources, tokens and done, and posts the question", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      streamResponse([
        sse({ type: "sources", sources: [{ n: 1, source: "a.pdf", page: 2, snippet: "x" }, { bad: true }] }),
        sse({ type: "token", text: "Hello " }, { type: "token", text: "world" }),
        sse({ type: "done", model: "m" }),
      ]),
    );
    vi.stubGlobal("fetch", fetchMock);
    const { h, calls } = handlers();

    await streamQuery("What is LoRA?", h, signal());

    expect(calls.sources).toEqual([[{ n: 1, source: "a.pdf", page: 2, snippet: "x" }]]); // invalid entry dropped
    expect(calls.tokens.join("")).toBe("Hello world");
    expect(calls.done).toBe(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://127.0.0.1:8000/query");
    expect(JSON.parse(init.body)).toEqual({ question: "What is LoRA?", stream: true });
  });

  it("reports an error event without also reporting an interrupted connection", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        streamResponse([sse({ type: "token", text: "par" }, { type: "error", message: "model down" })]),
      ),
    );
    const { h, calls } = handlers();
    await expect(streamQuery("q q q", h, signal())).resolves.toBeUndefined();
    expect(calls.errors).toEqual(["model down"]);
  });

  it("raises when the stream ends without a done event", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(streamResponse([sse({ type: "token", text: "x" })])));
    await expect(streamQuery("q q q", handlers().h, signal())).rejects.toMatchObject({ kind: "network" });
  });

  it("maps 429 with Retry-After to a rate-limit error that says how long to wait", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse({ detail: "Too many requests. Please slow down." }, 429, { "retry-after": "30" }),
      ),
    );
    const err = await streamQuery("q q q", handlers().h, signal()).catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ kind: "rate_limit", retryAfter: 30 });
    expect(err.message).toContain("Try again in 30 seconds");
  });

  it("shows the server's message for 503 (daily limit, model down, busy)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ detail: "The demo has reached its daily limit." }, 503)),
    );
    const err = await streamQuery("q q q", handlers().h, signal()).catch((e) => e);
    expect(err).toMatchObject({ kind: "unavailable", message: "The demo has reached its daily limit." });
  });

  it("gives a friendly message for validation and server errors, never raw details", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: [{ msg: "internal" }] }, 422)));
    expect(await streamQuery("q q q", handlers().h, signal()).catch((e) => e)).toMatchObject({ kind: "invalid" });

    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("<html>boom</html>", { status: 500 })));
    const err = await streamQuery("q q q", handlers().h, signal()).catch((e) => e);
    expect(err).toMatchObject({ kind: "server" });
    expect(err.message).not.toContain("boom");
  });

  it("turns a failed fetch into a network error", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    expect(await streamQuery("q q q", handlers().h, signal()).catch((e) => e)).toMatchObject({ kind: "network" });
  });

  it("lets aborts through untouched so the UI can show 'Stopped'", async () => {
    const abort = new DOMException("aborted", "AbortError");
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(abort));
    await expect(streamQuery("q q q", handlers().h, signal())).rejects.toBe(abort);
  });
});

describe("fetchSources", () => {
  it("returns the document list and tolerates junk entries", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ count: 3, sources: [{ source: "a" }, { nope: 1 }, { source: "b", created_at: "t" }] }, 200)),
    );
    expect(await fetchSources()).toEqual([{ source: "a", created_at: undefined }, { source: "b", created_at: "t" }]);
  });

  it("raises on failure", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({}, 500)));
    await expect(fetchSources()).rejects.toBeInstanceOf(ApiError);
  });
});

describe("formatWait", () => {
  it("uses friendly units", () => {
    expect(formatWait(30)).toBe("30 seconds");
    expect(formatWait(600)).toBe("10 minutes");
    expect(formatWait(3600)).toBe("60 minutes");
    expect(formatWait(7200)).toBe("2 hours");
  });
});

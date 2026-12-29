import { parseSSE } from "./sse";
import type { Source } from "./types";

export type ApiErrorKind = "network" | "rate_limit" | "unavailable" | "invalid" | "server";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly kind: ApiErrorKind,
    readonly retryAfter?: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export function isAbortError(e: unknown): boolean {
  return typeof e === "object" && e !== null && (e as { name?: string }).name === "AbortError";
}

function apiUrl(): string {
  // NEXT_PUBLIC_* values are inlined at build time, so this must be referenced literally.
  const url = process.env.NEXT_PUBLIC_API_URL;
  if (url) return url.replace(/\/+$/, "");
  if (process.env.NODE_ENV !== "production") return "http://127.0.0.1:8000";
  throw new ApiError("The app is not configured (NEXT_PUBLIC_API_URL is missing).", "server");
}

export function formatWait(seconds: number): string {
  if (seconds < 90) return `${Math.ceil(seconds)} seconds`;
  if (seconds < 5400) return `${Math.ceil(seconds / 60)} minutes`;
  return `${Math.ceil(seconds / 3600)} hours`;
}

async function toApiError(res: Response): Promise<ApiError> {
  let detail = "";
  try {
    const body: unknown = await res.json();
    const d = (body as { detail?: unknown } | null)?.detail;
    if (typeof d === "string") detail = d;
  } catch {
    /* body was not JSON */
  }
  const retry = Number(res.headers.get("retry-after"));
  const retryAfter = Number.isFinite(retry) && retry > 0 ? retry : undefined;

  if (res.status === 429) {
    const wait = retryAfter ? ` Try again in ${formatWait(retryAfter)}.` : "";
    return new ApiError(`${detail || "Too many requests."}${wait}`, "rate_limit", retryAfter);
  }
  if (res.status === 503) {
    return new ApiError(detail || "The service is temporarily unavailable.", "unavailable", retryAfter);
  }
  if (res.status === 422) {
    return new ApiError("Please ask a question between 3 and 1000 characters.", "invalid");
  }
  return new ApiError("Something went wrong. Please try again.", "server");
}

function cleanSources(value: unknown): Source[] {
  if (!Array.isArray(value)) return [];
  const out: Source[] = [];
  for (const item of value) {
    if (!item || typeof item !== "object") continue;
    const s = item as Record<string, unknown>;
    if (typeof s.n !== "number" || typeof s.source !== "string") continue;
    out.push({
      n: s.n,
      source: s.source,
      page: typeof s.page === "number" || typeof s.page === "string" ? s.page : null,
      snippet: typeof s.snippet === "string" ? s.snippet : undefined,
    });
  }
  return out;
}

export type StreamHandlers = {
  onSources(sources: Source[]): void;
  onToken(text: string): void;
  onError(message: string): void;
  onDone(): void;
};

const INTERRUPTED = "The connection was interrupted. Please try again.";

export async function streamQuery(
  question: string,
  handlers: StreamHandlers,
  signal: AbortSignal,
): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`${apiUrl()}/query`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, stream: true }),
      signal,
    });
  } catch (e) {
    if (isAbortError(e) || e instanceof ApiError) throw e;
    throw new ApiError("Can't reach the server. Check your connection and try again.", "network");
  }
  if (!res.ok) throw await toApiError(res);
  if (!res.body) throw new ApiError("The server returned an empty response.", "server");

  let finished = false;
  let reportedError = false;
  try {
    for await (const ev of parseSSE(res.body)) {
      switch (ev.type) {
        case "sources":
          handlers.onSources(cleanSources(ev.sources));
          break;
        case "token":
          if (typeof ev.text === "string") handlers.onToken(ev.text);
          break;
        case "error":
          reportedError = true;
          handlers.onError(typeof ev.message === "string" ? ev.message : "Something went wrong.");
          break;
        case "done":
          finished = true;
          handlers.onDone();
          break;
      }
    }
  } catch (e) {
    if (isAbortError(e)) throw e;
    throw new ApiError(INTERRUPTED, "network");
  }
  if (!finished && !reportedError) throw new ApiError(INTERRUPTED, "network");
}

export type CorpusItem = { source: string; created_at?: string };

export async function fetchSources(signal?: AbortSignal): Promise<CorpusItem[]> {
  let res: Response;
  try {
    res = await fetch(`${apiUrl()}/sources`, { signal });
  } catch (e) {
    if (isAbortError(e) || e instanceof ApiError) throw e;
    throw new ApiError("Can't reach the server.", "network");
  }
  if (!res.ok) throw await toApiError(res);
  const body: unknown = await res.json();
  const list = (body as { sources?: unknown } | null)?.sources;
  if (!Array.isArray(list)) return [];
  return list
    .filter((x): x is CorpusItem => !!x && typeof (x as CorpusItem).source === "string")
    .map((x) => ({ source: x.source, created_at: x.created_at }));
}

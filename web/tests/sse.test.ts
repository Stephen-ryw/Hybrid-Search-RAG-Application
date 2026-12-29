import { describe, expect, it } from "vitest";
import { parseSSE, type SSEEvent } from "@/lib/sse";
import { bodyStream } from "./helpers";

async function collect(chunks: string[]): Promise<SSEEvent[]> {
  const out: SSEEvent[] = [];
  for await (const ev of parseSSE(bodyStream(chunks))) out.push(ev);
  return out;
}

describe("parseSSE", () => {
  it("parses several events in one chunk", async () => {
    const events = await collect(['data: {"a":1}\n\ndata: {"a":2}\n\n']);
    expect(events).toEqual([{ a: 1 }, { a: 2 }]);
  });

  it("reassembles an event split across chunks, even mid-JSON", async () => {
    const events = await collect(['data: {"type":"tok', 'en","text":"hel', 'lo"}\n', "\n"]);
    expect(events).toEqual([{ type: "token", text: "hello" }]);
  });

  it("handles CRLF line endings, including a split CRLF", async () => {
    const events = await collect(['data: {"a":1}\r', '\n\r\ndata: {"a":2}\r\n\r\n']);
    expect(events).toEqual([{ a: 1 }, { a: 2 }]);
  });

  it("ignores comments, unknown fields and malformed JSON without breaking", async () => {
    const events = await collect([
      ": keep-alive\n\n",
      "event: ping\nid: 7\n\n",
      "data: {not json}\n\n",
      "data: [1,2]\n\n",
      'data: {"ok":true}\n\n',
    ]);
    expect(events).toEqual([{ ok: true }]);
  });

  it("flushes a final event that has no terminating blank line", async () => {
    expect(await collect(['data: {"last":true}'])).toEqual([{ last: true }]);
  });

  it("decodes multi-byte characters split across chunks", async () => {
    const bytes = new TextEncoder().encode('data: {"t":"é"}\n\n');
    const split = bytes.indexOf(0xc3) + 1; // cut the 2-byte character in half
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        c.enqueue(bytes.slice(0, split));
        c.enqueue(bytes.slice(split));
        c.close();
      },
    });
    const out: SSEEvent[] = [];
    for await (const ev of parseSSE(body)) out.push(ev);
    expect(out).toEqual([{ t: "é" }]);
  });
});

// Contract tests: the stream below was captured from the REAL backend code
// (app/generate.py stream_answer, serialized exactly as app/main.py sends it).
// If the backend's event format changes, these tests fail.
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it, vi } from "vitest";
import Chat from "@/components/Chat";
import { streamQuery } from "@/lib/api";
import { streamResponse } from "./helpers";

const here = dirname(fileURLToPath(import.meta.url));
const fixture = (name: string) => readFileSync(join(here, "fixtures", `backend_${name}.txt`), "utf8");

/** Split into small pieces, as a real network would, to exercise reassembly. */
function fragments(text: string, size = 17): string[] {
  const out: string[] = [];
  for (let i = 0; i < text.length; i += size) out.push(text.slice(i, i + size));
  return out;
}

function serve(name: string) {
  vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => streamResponse(fragments(fixture(name)))));
}

afterEach(() => vi.unstubAllGlobals());

async function ask(question: string) {
  render(<Chat />);
  await userEvent.type(screen.getByLabelText("Your question"), `${question}{Enter}`);
}

describe("real backend stream", () => {
  it("is parsed completely by the API client, even when fragmented", async () => {
    serve("answer");
    const tokens: string[] = [];
    let sources: unknown[] = [];
    let done = 0;
    await streamQuery(
      "What problem does LoRA solve?",
      { onSources: (s) => (sources = s), onToken: (t) => tokens.push(t), onError: () => {}, onDone: () => done++ },
      new AbortController().signal,
    );
    expect(tokens.join("")).toBe("LoRA freezes the weights and trains small matrices [1] instead of everything [2].");
    expect(sources).toHaveLength(2);
    expect(done).toBe(1);
  });

  it("renders a cited answer with working source badges", async () => {
    serve("answer");
    await ask("What problem does LoRA solve?");
    expect(await screen.findByText(/small matrices/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show source 1" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show source 2" })).toBeInTheDocument();
    expect(screen.getByText("Sources (2)")).toBeInTheDocument();
    expect(screen.getByText("Large language model (Wikipedia)")).toBeInTheDocument();
  });

  it("shows a refusal without any sources", async () => {
    serve("refusal");
    await ask("What is the best pizza topping?");
    expect(await screen.findByText("I don't know based on the provided documents.")).toBeInTheDocument();
    expect(screen.queryByText(/Sources \(/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Show source/ })).not.toBeInTheDocument();
  });

  it("shows a clear error, a retry button and no orphan sources when the model is down", async () => {
    serve("unavailable");
    await ask("What is LoRA?");
    expect(await screen.findByText("The language model is temporarily unavailable. Please try again shortly.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(screen.queryByText(/Sources \(/)).not.toBeInTheDocument();
  });
});

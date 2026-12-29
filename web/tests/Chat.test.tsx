import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import Chat from "@/components/Chat";
import { jsonResponse, sse, streamResponse } from "./helpers";

const SOURCES = [
  { n: 1, source: "https://arxiv.org/pdf/2106.09685", page: 2, snippet: "LoRA freezes the pretrained weights" },
  { n: 2, source: "https://en.wikipedia.org/wiki/Large_language_model", page: null, snippet: "Large language models" },
];

const goodAnswer = () =>
  streamResponse([
    sse({ type: "sources", sources: SOURCES }),
    sse({ type: "token", text: "LoRA trains small matrices [1]" }, { type: "token", text: " and is cheap [2]." }),
    sse({ type: "done", model: "m" }),
  ]);

afterEach(() => vi.unstubAllGlobals());

function lastRequestBody(fetchMock: ReturnType<typeof vi.fn>) {
  return JSON.parse(fetchMock.mock.calls.at(-1)![1].body);
}

describe("Chat", () => {
  it("shows suggested questions first and answers one when clicked", async () => {
    const fetchMock = vi.fn().mockImplementation(async () => goodAnswer());
    vi.stubGlobal("fetch", fetchMock);
    render(<Chat />);

    await userEvent.click(screen.getByRole("button", { name: "What problem does LoRA solve and how?" }));

    expect(await screen.findByText(/LoRA trains small matrices/)).toBeInTheDocument();
    expect(lastRequestBody(fetchMock)).toEqual({ question: "What problem does LoRA solve and how?", stream: true });
    expect(screen.queryByText("Try asking")).not.toBeInTheDocument(); // suggestions are replaced by the chat
  });

  it("renders citations as buttons that point at real source cards", async () => {
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => goodAnswer()));
    render(<Chat />);
    await userEvent.type(screen.getByLabelText("Your question"), "What is LoRA?{Enter}");

    const badge = await screen.findByRole("button", { name: "Show source 1" });
    expect(screen.getByRole("button", { name: "Show source 2" })).toBeInTheDocument();

    const sources = await screen.findByText("Sources (2)");
    expect(sources).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "LoRA: Low-Rank Adaptation of Large Language Models" })).toHaveAttribute(
      "href",
      "https://arxiv.org/abs/2106.09685",
    );
    expect(screen.getByText("p. 2")).toBeInTheDocument();

    await userEvent.click(badge);
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled();
  });

  it("opens answer links in a new tab safely", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async () =>
        streamResponse([sse({ type: "token", text: "See [the docs](https://example.com)." }, { type: "done" })]),
      ),
    );
    render(<Chat />);
    await userEvent.type(screen.getByLabelText("Your question"), "Where are the docs?{Enter}");
    const link = await screen.findByRole("link", { name: "the docs" });
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", expect.stringContaining("noopener"));
  });

  it("does not render raw HTML from the model", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async () =>
        streamResponse([
          sse({ type: "token", text: 'Hi <img src=x onerror="window.__pwned=1"> <script>window.__pwned=1</script>' }, { type: "done" }),
        ]),
      ),
    );
    const { container } = render(<Chat />);
    await userEvent.type(screen.getByLabelText("Your question"), "Try an injection{Enter}");
    await screen.findByText(/Hi/);
    expect(container.querySelector("img, script")).toBeNull();
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
  });

  it("validates input: needs 3+ characters, Shift+Enter adds a line instead of sending", async () => {
    const fetchMock = vi.fn().mockImplementation(async () => goodAnswer());
    vi.stubGlobal("fetch", fetchMock);
    render(<Chat />);
    const box = screen.getByLabelText("Your question");
    const ask = screen.getByRole("button", { name: "Ask" });

    expect(ask).toBeDisabled();
    await userEvent.type(box, "hi");
    expect(ask).toBeDisabled();
    await userEvent.type(box, " there{Shift>}{Enter}{/Shift}more");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(box).toHaveValue("hi there\nmore");
    expect(ask).toBeEnabled();
  });

  it("shows the server's message and retries the same question after an error", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ detail: "The demo has reached its daily limit." }, 503))
      .mockImplementation(async () => goodAnswer());
    vi.stubGlobal("fetch", fetchMock);
    render(<Chat />);
    await userEvent.type(screen.getByLabelText("Your question"), "What is LoRA?{Enter}");

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("The demo has reached its daily limit.")).toBeInTheDocument();

    await userEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findAllByText(/LoRA trains small matrices/)).not.toHaveLength(0);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(lastRequestBody(fetchMock).question).toBe("What is LoRA?");
  });

  it("keeps partial text and shows an error when the stream reports one", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async () =>
        streamResponse([
          sse({ type: "token", text: "Partial answer" }),
          sse({ type: "error", message: "The language model is temporarily unavailable." }, { type: "done" }),
        ]),
      ),
    );
    render(<Chat />);
    await userEvent.type(screen.getByLabelText("Your question"), "What is LoRA?{Enter}");
    expect(await screen.findByText("Partial answer")).toBeInTheDocument();
    expect(await screen.findByText("The language model is temporarily unavailable.")).toBeInTheDocument();
  });

  it("lets the user stop a running answer", async () => {
    let signal: AbortSignal | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((_url: string, init: RequestInit) => {
        signal = init.signal as AbortSignal;
        return new Promise((_resolve, reject) => {
          signal!.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        });
      }),
    );
    render(<Chat />);
    await userEvent.type(screen.getByLabelText("Your question"), "What is LoRA?{Enter}");

    await userEvent.click(await screen.findByRole("button", { name: "Stop" }));

    expect(await screen.findByText("Stopped.")).toBeInTheDocument();
    expect(signal!.aborted).toBe(true);
    await waitFor(() => expect(screen.getByRole("button", { name: "Ask" })).toBeInTheDocument()); // can ask again
  });

  it("ignores a second question while one is running", async () => {
    const fetchMock = vi.fn().mockImplementation(() => new Promise(() => {})); // never resolves
    vi.stubGlobal("fetch", fetchMock);
    render(<Chat />);
    const box = screen.getByLabelText("Your question");
    await userEvent.type(box, "First question{Enter}");
    await userEvent.type(box, "Second question{Enter}");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("starts a fresh chat", async () => {
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => goodAnswer()));
    render(<Chat />);
    await userEvent.type(screen.getByLabelText("Your question"), "What is LoRA?{Enter}");
    await screen.findByText(/LoRA trains small matrices/);

    await userEvent.click(screen.getByRole("button", { name: "New chat" }));
    expect(screen.getByText("Try asking")).toBeInTheDocument();
  });
});

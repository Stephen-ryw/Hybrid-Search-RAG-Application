"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, isAbortError, streamQuery } from "@/lib/api";
import { MAX_QUESTION, MIN_QUESTION, type Message } from "@/lib/types";
import { AssistantMessageView } from "./AssistantMessageView";
import { CorpusDialog } from "./CorpusDialog";

const SUGGESTIONS = [
  "What problem does LoRA solve and how?",
  "How does Self-RAG decide when to retrieve?",
  "What is the difference between RLHF and DPO?",
  "Why does the Transformer use multi-head attention?",
];

let counter = 0;
const newId = () => `${Date.now().toString(36)}-${(counter++).toString(36)}`;

export default function Chat() {
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);

  // Keep following the answer unless the reader scrolled up.
  useEffect(() => {
    const onScroll = () => {
      stickRef.current =
        window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 160;
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => {
    if (stickRef.current) bottomRef.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  const ask = useCallback(async (raw: string) => {
    const question = raw.trim();
    if (question.length < MIN_QUESTION || question.length > MAX_QUESTION) return;
    if (abortRef.current) return; // one question at a time

    const controller = new AbortController();
    abortRef.current = controller;
    setBusy(true);
    setInput("");
    stickRef.current = true;

    const id = newId();
    const answerId = `${id}-a`;
    setMessages((prev) => [
      ...prev,
      { id: `${id}-u`, role: "user", text: question },
      { id: answerId, role: "assistant", question, text: "", sources: [], status: "streaming" },
    ]);

    const patch = (fn: (m: Extract<Message, { role: "assistant" }>) => Extract<Message, { role: "assistant" }>) =>
      setMessages((prev) =>
        prev.map((m) => (m.id === answerId && m.role === "assistant" ? fn(m) : m)),
      );

    try {
      await streamQuery(
        question,
        {
          onSources: (sources) => patch((m) => ({ ...m, sources })),
          onToken: (t) => patch((m) => ({ ...m, text: m.text + t })),
          onError: (error) => patch((m) => ({ ...m, status: "error", error })),
          onDone: () => patch((m) => (m.status === "streaming" ? { ...m, status: "done" } : m)),
        },
        controller.signal,
      );
    } catch (e) {
      if (isAbortError(e)) {
        patch((m) => ({ ...m, status: "stopped" }));
      } else {
        const error = e instanceof ApiError ? e.message : "Something went wrong. Please try again.";
        patch((m) => ({ ...m, status: "error", error }));
      }
    } finally {
      abortRef.current = null;
      setBusy(false);
    }
  }, []);

  const stop = () => abortRef.current?.abort();

  const newChat = () => {
    abortRef.current?.abort();
    setMessages([]);
    setInput("");
  };

  const trimmed = input.trim();
  const canSend = !busy && trimmed.length >= MIN_QUESTION && trimmed.length <= MAX_QUESTION;
  const status =
    busy ? "Answering…" : messages.length > 0 ? "Answer ready." : "";

  return (
    <div className="mx-auto flex min-h-dvh w-full max-w-3xl flex-col px-4">
      <header className="flex items-start justify-between gap-4 py-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">AI Research Assistant</h1>
          <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
            Ask about foundational AI papers. Every answer cites its sources.
          </p>
        </div>
        <div className="flex shrink-0 gap-2">
          <CorpusDialog />
          {messages.length > 0 && (
            <button
              type="button"
              onClick={newChat}
              className="rounded-lg border border-zinc-300 px-3 py-1.5 text-sm hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
            >
              New chat
            </button>
          )}
        </div>
      </header>

      <main className="flex-1 pb-6">
        <p role="status" className="sr-only">
          {status}
        </p>

        {messages.length === 0 ? (
          <section aria-label="Suggested questions">
            <p className="mb-3 text-sm font-medium text-zinc-600 dark:text-zinc-400">Try asking</p>
            <div className="grid gap-2 sm:grid-cols-2">
              {SUGGESTIONS.map((q) => (
                <button
                  key={q}
                  type="button"
                  onClick={() => void ask(q)}
                  className="rounded-xl border border-zinc-200 bg-white p-3 text-left text-sm hover:border-indigo-400 hover:bg-indigo-50 dark:border-zinc-800 dark:bg-zinc-900 dark:hover:border-indigo-500 dark:hover:bg-zinc-800"
                >
                  {q}
                </button>
              ))}
            </div>
          </section>
        ) : (
          <ol className="space-y-5">
            {messages.map((m) => (
              <li key={m.id}>
                {m.role === "user" ? (
                  <p className="ml-auto w-fit max-w-[85%] rounded-2xl bg-indigo-600 px-4 py-2.5 text-[15px] text-white">
                    {m.text}
                  </p>
                ) : (
                  <AssistantMessageView message={m} onRetry={(q) => void ask(q)} />
                )}
              </li>
            ))}
          </ol>
        )}
        <div ref={bottomRef} />
      </main>

      <div className="sticky bottom-0 -mx-4 border-t border-zinc-200 bg-white/90 px-4 pt-3 pb-[max(env(safe-area-inset-bottom),0.75rem)] backdrop-blur dark:border-zinc-800 dark:bg-zinc-950/90">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void ask(input);
          }}
          className="flex items-end gap-2"
        >
          <label htmlFor="question" className="sr-only">
            Your question
          </label>
          <textarea
            id="question"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                void ask(input);
              }
            }}
            rows={1}
            maxLength={MAX_QUESTION}
            placeholder="Ask a question about the papers…"
            className="max-h-40 min-h-11 flex-1 resize-none rounded-xl border border-zinc-300 bg-white px-3.5 py-2.5 text-[15px] [field-sizing:content] focus-visible:outline-2 focus-visible:outline-indigo-500 dark:border-zinc-700 dark:bg-zinc-900"
          />
          {busy ? (
            <button
              type="button"
              onClick={stop}
              className="h-11 rounded-xl border border-zinc-300 px-4 text-sm font-medium hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
            >
              Stop
            </button>
          ) : (
            <button
              type="submit"
              disabled={!canSend}
              className="h-11 rounded-xl bg-indigo-600 px-5 text-sm font-medium text-white hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-40"
            >
              Ask
            </button>
          )}
        </form>
        <p className="mt-2 text-center text-xs text-zinc-500">
          {input.length > 800 ? `${input.length}/${MAX_QUESTION} · ` : ""}
          Each question is answered on its own. Answers come from public papers and can be
          wrong, so check the sources.
        </p>
      </div>
    </div>
  );
}

"use client";

import { memo, useCallback, useMemo, useRef, useState } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import { linkCitations } from "@/lib/citations";
import { describeSource } from "@/lib/sources";
import type { AssistantMessage } from "@/lib/types";

type Props = {
  message: AssistantMessage;
  onRetry: (question: string) => void;
};

function AssistantMessageViewImpl({ message, onRetry }: Props) {
  const [highlight, setHighlight] = useState<number | null>(null);
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const { id, sources, status, text, error, question } = message;

  const focusSource = useCallback(
    (n: number) => {
      document
        .getElementById(`src-${id}-${n}`)
        ?.scrollIntoView({ block: "center", behavior: "smooth" });
      setHighlight(n);
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(() => setHighlight(null), 1800);
    },
    [id],
  );

  const components = useMemo<Components>(
    () => ({
      a({ href, children }) {
        const cite = /^#cite-(\d+)$/.exec(href ?? "");
        if (cite) {
          const n = Number(cite[1]);
          if (!sources.some((s) => s.n === n)) return <span>[{n}]</span>;
          return (
            <button
              type="button"
              onClick={() => focusSource(n)}
              aria-label={`Show source ${n}`}
              className="mx-0.5 inline-flex h-5 min-w-5 -translate-y-px items-center justify-center rounded-full bg-indigo-100 px-1 text-xs font-semibold text-indigo-700 hover:bg-indigo-200 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-500 dark:bg-indigo-950 dark:text-indigo-300 dark:hover:bg-indigo-900"
            >
              {n}
            </button>
          );
        }
        return (
          <a href={href} target="_blank" rel="noopener noreferrer" className="underline">
            {children}
          </a>
        );
      },
    }),
    [sources, focusSource],
  );

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard unavailable (insecure context or denied) */
    }
  };

  const waiting = status === "streaming" && text === "";
  // Sources arrive before the answer; if the answer then failed, a bare source list would mislead.
  const showSources = sources.length > 0 && !(status === "error" && text === "");

  return (
    <article
      aria-busy={status === "streaming"}
      className="rounded-2xl border border-zinc-200 bg-white p-4 shadow-sm dark:border-zinc-800 dark:bg-zinc-900"
    >
      {waiting && (
        <p className="animate-pulse text-sm text-zinc-500">
          {sources.length > 0 ? "Writing the answer…" : "Searching the papers…"}
        </p>
      )}

      {text !== "" && (
        <div className="text-[15px] leading-7 [&_code]:rounded [&_code]:bg-zinc-100 [&_code]:px-1 [&_code]:py-0.5 [&_code]:text-sm dark:[&_code]:bg-zinc-800 [&_ol]:mb-3 [&_ol]:list-decimal [&_ol]:pl-6 [&_p]:mb-3 [&_p:last-child]:mb-0 [&_pre]:mb-3 [&_pre]:overflow-x-auto [&_pre]:rounded-lg [&_pre]:bg-zinc-100 [&_pre]:p-3 dark:[&_pre]:bg-zinc-800 [&_strong]:font-semibold [&_ul]:mb-3 [&_ul]:list-disc [&_ul]:pl-6">
          <ReactMarkdown components={components}>{linkCitations(text)}</ReactMarkdown>
          {status === "streaming" && (
            <span aria-hidden className="ml-0.5 inline-block h-4 w-1.5 animate-pulse bg-zinc-400 align-middle" />
          )}
        </div>
      )}

      {status === "stopped" && <p className="mt-2 text-sm text-zinc-500">Stopped.</p>}

      {status === "error" && (
        <div role="alert" className="mt-3 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800 dark:border-red-900 dark:bg-red-950 dark:text-red-200">
          <p>{error ?? "Something went wrong."}</p>
          <button
            type="button"
            onClick={() => onRetry(question)}
            className="mt-2 rounded-md border border-red-300 px-2.5 py-1 font-medium hover:bg-red-100 dark:border-red-800 dark:hover:bg-red-900"
          >
            Try again
          </button>
        </div>
      )}

      {showSources && (
        <details open className="mt-4 border-t border-zinc-200 pt-3 dark:border-zinc-800">
          <summary className="cursor-pointer text-sm font-medium text-zinc-600 dark:text-zinc-400">
            Sources ({sources.length})
          </summary>
          <ol className="mt-3 space-y-2">
            {sources.map((s) => {
              const info = describeSource(s.source);
              return (
                <li
                  key={s.n}
                  id={`src-${id}-${s.n}`}
                  className={`flex gap-3 rounded-lg border p-3 text-sm transition-shadow ${
                    highlight === s.n
                      ? "border-indigo-400 ring-2 ring-indigo-400"
                      : "border-zinc-200 dark:border-zinc-800"
                  }`}
                >
                  <span className="mt-0.5 inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-indigo-100 px-1 text-xs font-semibold text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300">
                    {s.n}
                  </span>
                  <div className="min-w-0">
                    <p className="font-medium">
                      {info.href ? (
                        <a href={info.href} target="_blank" rel="noopener noreferrer" className="underline decoration-zinc-400 underline-offset-2 hover:decoration-current">
                          {info.label}
                        </a>
                      ) : (
                        info.label
                      )}
                      {s.page !== null && s.page !== undefined && (
                        <span className="ml-2 font-normal text-zinc-500">p. {s.page}</span>
                      )}
                    </p>
                    {info.detail && <p className="text-xs text-zinc-500">{info.detail}</p>}
                    {s.snippet && (
                      <p className="mt-1 line-clamp-2 text-zinc-600 italic dark:text-zinc-400">“{s.snippet.trim()}…”</p>
                    )}
                  </div>
                </li>
              );
            })}
          </ol>
        </details>
      )}

      {status === "done" && text !== "" && (
        <div className="mt-3 flex justify-end">
          <button
            type="button"
            onClick={copy}
            className="rounded-md px-2 py-1 text-xs text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
          >
            {copied ? "Copied" : "Copy answer"}
          </button>
        </div>
      )}
    </article>
  );
}

export const AssistantMessageView = memo(AssistantMessageViewImpl);

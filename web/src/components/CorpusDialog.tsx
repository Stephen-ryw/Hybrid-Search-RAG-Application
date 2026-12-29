"use client";

import { useRef, useState } from "react";
import { fetchSources, type CorpusItem } from "@/lib/api";
import { describeSource } from "@/lib/sources";

type State = { status: "idle" | "loading" | "ready" | "error"; items: CorpusItem[] };

export function CorpusDialog() {
  const dialog = useRef<HTMLDialogElement>(null);
  const [state, setState] = useState<State>({ status: "idle", items: [] });

  const load = async () => {
    setState({ status: "loading", items: [] });
    try {
      const items = await fetchSources();
      setState({ status: "ready", items });
    } catch {
      setState({ status: "error", items: [] });
    }
  };

  const open = () => {
    dialog.current?.showModal();
    if (state.status === "idle" || state.status === "error") void load();
  };

  const entries = state.items
    .map((item) => ({ item, info: describeSource(item.source) }))
    .sort((a, b) => a.info.label.localeCompare(b.info.label));

  return (
    <>
      <button
        type="button"
        onClick={open}
        className="rounded-lg border border-zinc-300 px-3 py-1.5 text-sm hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
      >
        Library
      </button>
      <dialog
        ref={dialog}
        aria-labelledby="library-title"
        onClick={(e) => {
          if (e.target === dialog.current) dialog.current?.close();
        }}
        className="m-auto max-h-[80dvh] w-[min(92vw,40rem)] rounded-2xl border border-zinc-200 bg-white p-0 text-zinc-900 backdrop:bg-black/50 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100"
      >
        <div className="flex items-center justify-between border-b border-zinc-200 px-5 py-4 dark:border-zinc-800">
          <h2 id="library-title" className="text-lg font-semibold">
            What the assistant has read{state.status === "ready" ? ` (${entries.length})` : ""}
          </h2>
          <form method="dialog">
            <button className="rounded-md px-2 py-1 text-sm hover:bg-zinc-100 dark:hover:bg-zinc-800">Close</button>
          </form>
        </div>
        <div className="max-h-[60dvh] overflow-y-auto px-5 py-4">
          {state.status === "loading" && <p className="text-sm text-zinc-500">Loading…</p>}
          {state.status === "error" && (
            <p role="alert" className="text-sm text-red-700 dark:text-red-300">
              Couldn’t load the list.{" "}
              <button type="button" onClick={() => void load()} className="underline">
                Retry
              </button>
            </p>
          )}
          {state.status === "ready" && entries.length === 0 && (
            <p className="text-sm text-zinc-500">No documents yet.</p>
          )}
          <ul className="space-y-2">
            {entries.map(({ item, info }) => (
              <li key={item.source} className="text-sm">
                {info.href ? (
                  <a href={info.href} target="_blank" rel="noopener noreferrer" className="underline decoration-zinc-400 underline-offset-2">
                    {info.label}
                  </a>
                ) : (
                  info.label
                )}
                {info.detail && <span className="ml-2 text-xs text-zinc-500">{info.detail}</span>}
              </li>
            ))}
          </ul>
        </div>
      </dialog>
    </>
  );
}

"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { LoadError } from "@/components/load-error";
import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import { CHAT_PAGE, chatName, foundInMessages, listChats } from "@/lib/api/chats";
import type { Conversation } from "@/lib/api/nexoro";

/** Every chat of the workspace, the last used first, with search in names and messages. */
export default function ChatsPage() {
  const { tenantId, agents } = useOffice();
  const { explain } = useGuard();
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState(""); // what the server is asked for: the box, once typing pauses
  const [page, setPage] = useState<{ q: string; chats: Conversation[]; more: boolean } | null>(
    null,
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const latest = useRef(search); // an answer for an earlier search is dropped
  const shown = page?.q === search ? page : null;

  useEffect(() => {
    const timer = setTimeout(() => setSearch(query.trim()), 250);
    return () => clearTimeout(timer);
  }, [query]);
  useEffect(() => {
    latest.current = search;
    let off = false;
    listChats(tenantId, { q: search })
      .then((chats) => {
        if (off) return;
        setPage({ q: search, chats, more: chats.length === CHAT_PAGE });
        setError(null);
      })
      .catch((e: unknown) => {
        if (!off) setError(explain(e, "Could not load your chats."));
      });
    return () => {
      off = true;
    };
  }, [tenantId, search, attempt, explain]);

  function showMore() {
    if (!shown) return;
    setBusy(true);
    listChats(tenantId, { q: search, after: shown.chats.at(-1) })
      .then((next) => {
        if (latest.current !== search) return;
        const seen = new Set(shown.chats.map((c) => c.id));
        const chats = [...shown.chats, ...next.filter((c) => !seen.has(c.id))];
        setPage({ q: search, chats, more: next.length === CHAT_PAGE });
        setError(null);
      })
      .catch((e: unknown) => setError(explain(e, "Could not load more chats.")))
      .finally(() => setBusy(false));
  }

  const names = new Map(agents.state === "ok" ? agents.data.map((a) => [a.id, a.name]) : []);
  return (
    <main className="arrive mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <header className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">Chats</h1>
        <p className="text-sm text-(--muted)">
          Everything you and your colleagues have asked your agents, the last used first.
        </p>
      </header>
      <input
        type="search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        maxLength={200}
        placeholder="Search names and messages"
        aria-label="Search chats"
        className="rounded-xl border border-(--line) bg-(--surface) px-3 py-2 text-sm"
      />
      {error && !shown ? (
        <LoadError
          message={error}
          onRetry={() => {
            setError(null);
            setAttempt((n) => n + 1);
          }}
        />
      ) : error ? (
        <p role="alert" className="text-sm text-red-700">
          {error}
        </p>
      ) : null}
      {!shown ? (
        error ? null : (
          <p className="text-sm text-(--muted)">Loading…</p>
        )
      ) : shown.chats.length === 0 ? (
        <p role="status" className="text-sm text-(--muted)">
          {search
            ? "No chat has these words. Messages are searched by whole words."
            : "No chats yet. Ask the Lead Agent something on Overview."}
        </p>
      ) : (
        <ul className="flex flex-col divide-y divide-(--line) rounded-2xl border border-(--line) bg-(--surface)">
          {shown.chats.map((c) => (
            <li key={c.id}>
              <Link
                href={`/app/${tenantId}/chat/${c.id}`}
                className="flex flex-col gap-0.5 px-4 py-3 transition-colors hover:bg-(--accent-soft)"
              >
                <span className="truncate text-sm font-medium">{chatName(c)}</span>
                <span className="text-xs text-(--muted)">
                  {(c.agent_id && names.get(c.agent_id)) || "No agent"} ·{" "}
                  {new Date(c.last_message_at ?? c.created_at).toLocaleString()}
                  {foundInMessages(c, search) ? " · found in the messages" : ""}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      {shown?.more ? (
        <button
          type="button"
          onClick={showMore}
          disabled={busy}
          className="self-start rounded-xl border border-(--line) bg-(--surface) px-4 py-2 text-sm hover:border-(--accent) disabled:opacity-50"
        >
          {busy ? "Loading…" : "Show more"}
        </button>
      ) : null}
    </main>
  );
}

"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { AskAnOwner, KnowledgeForm, MAIN_BUTTON, BUTTON } from "@/components/knowledge-form";
import { KnowledgeTabs } from "@/components/knowledge-tabs";
import { LoadError } from "@/components/load-error";
import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import {
  addText,
  listFound,
  listSources,
  matchingLine,
  ROWS,
  searchKnowledge,
  waitingCounts,
  type Hit,
  type Source,
  type Text,
} from "@/lib/api/knowledge";

type Loaded = { sources: Source[]; waiting: Map<string, number>; more: boolean };

/** What the company told its agents: price lists, opening hours, house rules. */
export default function KnowledgePage() {
  const { tenantId, me } = useOffice();
  const { explain } = useGuard();
  const router = useRouter();
  const viewer = me?.memberships.find((m) => m.tenant_id === tenantId)?.role === "viewer";
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [found, setFound] = useState<{ words: string; hits: Hit[] } | null>(null);
  const root = `/app/${tenantId}/knowledge`;

  useEffect(() => {
    let off = false;
    Promise.all([listSources(tenantId), listFound(tenantId)])
      .then(([sources, facts]) => {
        if (off) return;
        setLoaded({ sources, waiting: waitingCounts(facts), more: facts.length >= ROWS });
      })
      .catch((e: unknown) => {
        if (!off) setError(explain(e, "Could not load your documents."));
      });
    return () => {
      off = true;
    };
  }, [tenantId, explain]);

  const add = useCallback(
    async (text: Text) => {
      try {
        const source = await addText(tenantId, text);
        if (source.status !== "ready")
          return "This text could not be read. Check it and try again.";
        if (loaded?.sources.some((s) => s.id === source.id))
          return `You already have this text: “${source.title}”.`;
        router.push(`${root}/${source.id}`);
        return null;
      } catch (e) {
        return explain(e, "Could not save the text.");
      }
    },
    [tenantId, loaded, router, root, explain],
  );

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const words = String(new FormData(event.currentTarget).get("q") ?? "").trim();
    setError(null);
    if (!words) return setFound(null);
    try {
      setFound({ words, hits: await searchKnowledge(tenantId, words) });
    } catch (e) {
      setError(explain(e, "Could not search."));
    }
  }

  const ready = loaded?.sources.filter((s) => s.status === "ready") ?? [];
  const removed = loaded?.sources.filter((s) => s.status === "removed") ?? [];
  return (
    <main className="arrive mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <h1 className="text-2xl font-semibold tracking-tight">Knowledge</h1>
          <p className="text-sm text-(--muted)">What your agents know about your company.</p>
        </div>
        {loaded && !viewer && !adding ? (
          <button type="button" onClick={() => setAdding(true)} className={MAIN_BUTTON}>
            Add text
          </button>
        ) : null}
      </header>
      <KnowledgeTabs tenantId={tenantId} here="documents" />
      {viewer ? (
        <AskAnOwner />
      ) : (
        <>
          {adding ? <KnowledgeForm onSave={add} onCancel={() => setAdding(false)} /> : null}
          {error && !loaded ? (
            <LoadError message={error} />
          ) : error ? (
            <p role="alert" className="text-sm text-red-700">
              {error}
            </p>
          ) : null}
          {!loaded && !error ? <p className="text-sm text-(--muted)">Loading…</p> : null}
          {ready.length > 0 ? (
            <form role="search" onSubmit={(e) => void search(e)} className="flex gap-2">
              <input
                type="search"
                name="q"
                maxLength={500}
                aria-label="Search your documents"
                placeholder="Search your documents"
                className="min-w-0 flex-1 rounded-lg border border-(--line) bg-(--surface) px-3 py-2 text-sm"
              />
              <button type="submit" className={BUTTON}>
                Search
              </button>
            </form>
          ) : null}
          {found ? (
            <section aria-live="polite" className="flex flex-col gap-3">
              <div className="flex items-baseline justify-between gap-3">
                <h2 className="text-sm font-medium break-words">
                  {found.hits.length === 0 ? "Nothing found for" : "Found for"} “{found.words}”
                </h2>
                <button
                  type="button"
                  onClick={() => setFound(null)}
                  className="cursor-pointer text-sm whitespace-nowrap underline underline-offset-4"
                >
                  Show all
                </button>
              </div>
              {found.hits.map(({ section, source_title }) => (
                <Link
                  key={section.id}
                  href={`${root}/${section.source_id}`}
                  className="rounded-xl border border-(--line) px-4 py-3 text-sm transition-colors hover:bg-neutral-100"
                >
                  <span className="block font-medium break-words">{source_title}</span>
                  <span className="block break-words text-(--muted)">
                    {matchingLine(section.text, found.words)}
                  </span>
                </Link>
              ))}
            </section>
          ) : ready.length > 0 ? (
            <ul className="divide-y divide-(--line) border-y border-(--line)">
              {ready.map((s) => {
                const count = loaded?.waiting.get(s.id) ?? 0;
                return (
                  <li key={s.id}>
                    <Link
                      href={`${root}/${s.id}`}
                      className="flex flex-wrap items-baseline justify-between gap-x-4 py-3 text-sm transition-colors hover:text-(--accent)"
                    >
                      <span className="min-w-0 font-medium break-words">{s.title}</span>
                      <span className="text-xs text-(--muted)">
                        {count > 0 ? (
                          <span className="text-(--wait)">
                            {count}
                            {loaded?.more ? "+" : ""} {count === 1 ? "fact" : "facts"} to check
                            ·{" "}
                          </span>
                        ) : null}
                        {new Date(s.created_at).toLocaleDateString()}
                      </span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          ) : loaded && !adding ? (
            <p className="text-sm text-(--muted)">
              Add your price list, opening hours or house rules. Your agents use them in their
              answers.
            </p>
          ) : null}
          {removed.length > 0 && !found ? (
            <details className="text-sm text-(--muted)">
              <summary className="cursor-pointer">Removed documents ({removed.length})</summary>
              <ul className="mt-2 flex flex-col gap-1">
                {removed.map((s) => (
                  <li key={s.id}>
                    <Link
                      href={`${root}/${s.id}`}
                      className="break-words underline underline-offset-4"
                    >
                      {s.title}
                    </Link>
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
        </>
      )}
    </main>
  );
}

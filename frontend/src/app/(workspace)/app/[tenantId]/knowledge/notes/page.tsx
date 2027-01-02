"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { AskAnOwner, BUTTON, MAIN_BUTTON } from "@/components/knowledge-form";
import { KnowledgeTabs } from "@/components/knowledge-tabs";
import { LoadError } from "@/components/load-error";
import { NoteForm } from "@/components/note-form";
import { NoteRow } from "@/components/note-row";
import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import { listSources } from "@/lib/api/knowledge";
import { addNote, listNotes, NOTE_PAGE, noteDocument, type Note } from "@/lib/api/notes";

type Page = { q: string; stopped: boolean; notes: Note[]; more: boolean };
type Done = { text: string; document: string | null };

/** The single facts agents are given: find one, add one, correct or stop a wrong one. */
export default function NotesPage() {
  const { tenantId, me } = useOffice();
  const { explain } = useGuard();
  const role = me?.memberships.find((m) => m.tenant_id === tenantId)?.role;
  const viewer = role === "viewer";
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState(""); // what the server is asked for: the box, once typing pauses
  const [stopped, setStopped] = useState(false);
  const [page, setPage] = useState<Page | null>(null);
  const [documents, setDocuments] = useState(new Map<string, string>());
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<Done | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const wanted = `${stopped} ${search}`;
  const latest = useRef(wanted); // an answer for an earlier list is dropped
  const shown = page?.q === search && page.stopped === stopped ? page : null;

  useEffect(() => {
    const timer = setTimeout(() => setSearch(query.trim()), 250);
    return () => clearTimeout(timer);
  }, [query]);
  useEffect(() => {
    if (!role || viewer) return;
    listSources(tenantId).then(
      (all) => setDocuments(new Map(all.map((s) => [s.id, s.title]))),
      () => {}, // only the names: the links work without them
    );
  }, [tenantId, role, viewer]);
  useEffect(() => {
    latest.current = `${stopped} ${search}`;
    if (!role || viewer) return;
    let off = false;
    listNotes(tenantId, { q: search, stopped })
      .then((notes) => {
        if (off) return;
        setPage({ q: search, stopped, notes, more: notes.length === NOTE_PAGE });
        setError(null);
      })
      .catch((e: unknown) => {
        if (!off) setError(explain(e, "Could not load the notes."));
      });
    return () => {
      off = true;
    };
  }, [tenantId, role, viewer, search, stopped, attempt, explain]);

  function showMore() {
    if (!shown) return;
    setBusy(true);
    listNotes(tenantId, { q: search, stopped, after: shown.notes.at(-1) })
      .then((next) => {
        if (latest.current !== wanted) return;
        setPage((now) => {
          const seen = new Set(now?.notes.map((n) => n.id));
          const notes = [...(now?.notes ?? []), ...next.filter((n) => !seen.has(n.id))];
          return { q: search, stopped, notes, more: next.length === NOTE_PAGE };
        });
        setError(null);
      })
      .catch((e: unknown) => setError(explain(e, "Could not load more notes.")))
      .finally(() => setBusy(false));
  }
  /** The note leaves the list, or its corrected version takes its place. */
  function settle(old: Note, text: string, next?: Note) {
    setPage(
      (now) =>
        now && { ...now, notes: now.notes.flatMap((n) => (n.id !== old.id ? n : (next ?? []))) },
    );
    setDone({ text, document: old.status === "active" ? noteDocument(old) : null });
  }
  async function add(text: string) {
    try {
      await addNote(tenantId, text);
    } catch (e) {
      return explain(e, "Could not save the note.");
    }
    setAdding(false);
    setQuery("");
    setSearch("");
    setStopped(false);
    setAttempt((n) => n + 1);
    setDone({ text: "Saved. Agents can use it from their next answer on.", document: null });
    return null;
  }

  return (
    <main className="arrive mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <h1 className="text-2xl font-semibold tracking-tight">Notes</h1>
          <p className="text-sm text-(--muted)">
            Single facts your agents work with, from your documents or written by you.
          </p>
        </div>
        {role && !viewer && !adding ? (
          <button
            type="button"
            onClick={() => {
              setDone(null);
              setAdding(true);
            }}
            className={MAIN_BUTTON}
          >
            Add a note
          </button>
        ) : null}
      </header>
      <KnowledgeTabs tenantId={tenantId} here="notes" />
      {viewer ? (
        <AskAnOwner />
      ) : (
        <>
          {adding ? <NoteForm onSave={add} onCancel={() => setAdding(false)} /> : null}
          <div className="flex flex-wrap items-center gap-x-5 gap-y-3">
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              maxLength={200}
              placeholder="Search notes"
              aria-label="Search notes"
              className="min-w-0 flex-1 basis-56 rounded-lg border border-(--line) bg-(--surface) px-3 py-2 text-sm"
            />
            <label className="flex cursor-pointer items-center gap-2 py-2 text-sm">
              <input
                type="checkbox"
                checked={stopped}
                onChange={(e) => {
                  setDone(null);
                  setStopped(e.target.checked);
                }}
                className="size-4 accent-(--accent)"
              />
              Show stopped notes
            </label>
          </div>
          <div role="status" className="text-sm empty:hidden">
            {done ? (
              <p className="rounded-xl border border-(--line) bg-(--surface) px-4 py-3">
                {done.text}
                {done.document ? (
                  <>
                    {" "}
                    The document may still say the old thing:{" "}
                    <Link
                      href={`/app/${tenantId}/knowledge/${done.document}`}
                      className="underline underline-offset-4"
                    >
                      change it in {documents.get(done.document) ?? "the document"} too
                    </Link>
                    .
                  </>
                ) : null}
              </p>
            ) : null}
          </div>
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
          ) : shown.notes.length === 0 ? (
            <p role="status" className="text-sm text-(--muted)">
              {search
                ? "No note has these words."
                : stopped
                  ? "No note was stopped or corrected."
                  : "No notes yet. Confirm the facts found in a document, or add a note here."}
            </p>
          ) : (
            <ul className="divide-y divide-(--line) border-y border-(--line)">
              {shown.notes.map((n) => (
                <NoteRow
                  key={n.id}
                  tenantId={tenantId}
                  note={n}
                  documents={documents}
                  owner={role === "owner"}
                  onCorrected={(next) => settle(n, `Corrected. ${OLD_CHATS}`, next)}
                  onStopped={() => settle(n, `Stopped. ${OLD_CHATS}`)}
                  onDeleted={() => settle(n, "Deleted for good.")}
                />
              ))}
            </ul>
          )}
          {shown?.more ? (
            <button
              type="button"
              onClick={showMore}
              disabled={busy}
              className={`${BUTTON} self-start`}
            >
              {busy ? "Loading…" : "Show more"}
            </button>
          ) : null}
        </>
      )}
    </main>
  );
}

const OLD_CHATS =
  "This counts from the next answer on. A chat that already has the old answer can still repeat it, so ask again in a new chat.";

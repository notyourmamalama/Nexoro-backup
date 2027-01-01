"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { AskAnOwner, BUTTON, KnowledgeForm, MAIN_BUTTON } from "@/components/knowledge-form";
import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import { ApiError } from "@/lib/api/client";
import {
  confirmedOther,
  confirmFact,
  findAgain,
  getSource,
  getSourceContent,
  listConfirmed,
  listFound,
  rejectFact,
  removeSource,
  replaceText,
  stopUsing,
  type ConfirmedFact,
  type FoundFact,
  type Source,
  type Text,
} from "@/lib/api/knowledge";

type Loaded = {
  source: Source;
  /** null for a document that is not plain text, and for a removed one */
  text: string | null;
  found: FoundFact[];
  confirmed: ConfirmedFact[];
};
const AT_ONCE = 4; // confirmations sent side by side
const conflict = (e: unknown) => e instanceof ApiError && e.status === 409;

async function load(tenantId: string, id: string): Promise<Loaded> {
  const source = await getSource(tenantId, id);
  const ready = source.status === "ready";
  const [text, found, confirmed] = await Promise.all([
    ready && source.media_type === "text/plain"
      ? getSourceContent(tenantId, id).then((blob) => blob.text())
      : null,
    ready ? listFound(tenantId, id) : [],
    listConfirmed(tenantId, id),
  ]);
  // in the order of the text, so a price list can be checked from top to bottom
  const at = (fact: FoundFact) => text?.indexOf(fact.evidence.quote) ?? 0;
  found.sort((a, b) => at(a) - at(b));
  confirmed.sort((a, b) => a.content.localeCompare(b.content, undefined, { numeric: true }));
  return { source, text, found, confirmed };
}

/** One document: its text, the facts found in it, and the facts a person confirmed from it. */
export default function DocumentPage() {
  const { tenantId, me } = useOffice();
  const { sourceId } = useParams<{ sourceId: string }>();
  const { explain } = useGuard();
  const role = me?.memberships.find((m) => m.tenant_id === tenantId)?.role;
  const [data, setData] = useState<Loaded | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState(false);

  useEffect(() => {
    let off = false;
    load(tenantId, sourceId)
      .then((next) => {
        if (!off) setData(next);
      })
      .catch((e: unknown) => {
        if (!off) setError(explain(e, "Could not load this document."));
      });
    return () => {
      off = true;
    };
  }, [tenantId, sourceId, explain]);

  /** Runs one change, then shows what the server has now. */
  const change = useCallback(
    async (work: () => Promise<string | void>) => {
      setBusy(true);
      setError(null);
      setNote(null);
      try {
        const said = await work();
        setData(await load(tenantId, sourceId));
        setNote(said ?? null);
      } catch (e) {
        setError(explain(e, "That did not work. Please try again."));
      } finally {
        setBusy(false);
      }
    },
    [tenantId, sourceId, explain],
  );

  const confirm = (facts: FoundFact[]) =>
    change(async () => {
      let clash = false;
      let done = 0;
      for (let i = 0; i < facts.length; i += AT_ONCE) {
        const some = facts.slice(i, i + AT_ONCE);
        const results = await Promise.allSettled(
          some.map((f) => confirmFact(tenantId, f.id, confirmedOther(f)?.memory_id)),
        );
        for (const result of results) {
          if (result.status === "fulfilled") done += 1;
          else if (conflict(result.reason)) clash = true;
          else throw result.reason;
        }
        if (facts.length > AT_ONCE) setNote(`Confirming ${done} of ${facts.length}…`);
      }
      const said = `${done} ${done === 1 ? "fact" : "facts"} confirmed.`;
      if (!clash) return said;
      await findAgain(tenantId, sourceId); // compares them with what is confirmed by now
      return `${said} Some say something else than a fact confirmed meanwhile: please choose below.`;
    });

  async function save(text: Text): Promise<string | null> {
    if (!data) return null;
    try {
      await replaceText(tenantId, sourceId, { ...text, version: data.source.version });
      setData(await load(tenantId, sourceId));
      setEditing(false);
      setNote("Saved. Facts you confirmed earlier stay valid until you stop using them.");
      return null;
    } catch (e) {
      return conflict(e)
        ? "Someone changed this document meanwhile, or another document has the same text. Copy your text and reload the page."
        : explain(e, "Could not save the text.");
    }
  }

  async function download() {
    setError(null);
    try {
      const url = URL.createObjectURL(await getSourceContent(tenantId, sourceId));
      const link = document.createElement("a");
      link.href = url;
      link.download = `${data?.source.title ?? "document"}.txt`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (e) {
      setError(explain(e, "Download failed."));
    }
  }

  const back = (
    <Link
      href={`/app/${tenantId}/knowledge`}
      className="self-start text-sm text-(--muted) underline-offset-4 hover:underline"
    >
      ← Knowledge
    </Link>
  );
  const frame = "arrive mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10";
  if (role === "viewer" || !data)
    return (
      <main className={frame}>
        {back}
        {role === "viewer" ? (
          <AskAnOwner />
        ) : error ? (
          <p role="alert" className="text-sm text-red-700">
            {error}
          </p>
        ) : (
          <p className="text-sm text-(--muted)">Loading…</p>
        )}
      </main>
    );

  const { source, text, found, confirmed } = data;
  const gone = source.status === "removed";
  const mine = role === "owner" || source.created_by === me?.user_id;
  const simple = found.filter((f) => !confirmedOther(f));
  const small =
    "cursor-pointer whitespace-nowrap text-sm underline underline-offset-4 disabled:opacity-60";
  return (
    <main className={frame}>
      {back}
      <header className="flex flex-col gap-3">
        <h1 className="text-2xl font-semibold tracking-tight break-words">{source.title}</h1>
        <p className="text-sm text-(--muted)">
          {gone
            ? "Removed. Your agents no longer read this document."
            : `Added ${new Date(source.created_at).toLocaleDateString()}${
                source.version > 1
                  ? `, changed ${new Date(source.updated_at).toLocaleDateString()}`
                  : ""
              }`}
        </p>
        {gone || editing ? null : (
          <div className="flex flex-wrap gap-2">
            {mine && text !== null ? (
              <button
                type="button"
                disabled={busy}
                onClick={() => setEditing(true)}
                className={BUTTON}
              >
                Edit
              </button>
            ) : null}
            <button type="button" onClick={() => void download()} className={BUTTON}>
              Download
            </button>
            {mine && !removing ? (
              <button
                type="button"
                disabled={busy}
                onClick={() => setRemoving(true)}
                className={BUTTON}
              >
                Remove
              </button>
            ) : null}
          </div>
        )}
        {removing ? (
          <div
            role="group"
            aria-label="Remove this document"
            className="flex flex-col gap-3 rounded-xl border border-(--line) p-4 text-sm"
          >
            <p>
              Remove this document? Its text is deleted for good. Facts you confirmed from it stay
              valid until you stop using them.
            </p>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  void change(async () => {
                    await removeSource(tenantId, sourceId);
                    setRemoving(false);
                  })
                }
                className={`${BUTTON} text-red-700`}
              >
                Remove it
              </button>
              <button type="button" autoFocus onClick={() => setRemoving(false)} className={BUTTON}>
                Keep it
              </button>
            </div>
          </div>
        ) : null}
      </header>
      <p role="status" className="text-sm text-(--muted) empty:hidden">
        {note}
      </p>
      {error ? (
        <p role="alert" className="text-sm text-red-700">
          {error}
        </p>
      ) : null}
      {editing && text !== null ? (
        <KnowledgeForm
          start={{ title: source.title, text }}
          onSave={save}
          onCancel={() => setEditing(false)}
        />
      ) : (
        <>
          {found.length > 0 ? (
            <section aria-labelledby="found" className="flex flex-col gap-3">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 id="found" className="font-medium">
                  Facts to check ({found.length})
                </h2>
                {simple.length > 1 ? (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void confirm(simple)}
                    className={MAIN_BUTTON}
                  >
                    {simple.length === found.length
                      ? "Confirm all shown"
                      : `Confirm the other ${simple.length}`}
                  </button>
                ) : null}
              </div>
              <p className="text-sm text-(--muted)">
                Your agents already read this document. A confirmed fact counts as certain for them.
              </p>
              <ul className="divide-y divide-(--line) border-y border-(--line)">
                {found.map((f) => {
                  const other = confirmedOther(f);
                  return (
                    <li
                      key={f.id}
                      className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-2 py-3 text-sm"
                    >
                      <div className="min-w-0">
                        <p className="break-words">{f.content}</p>
                        {f.evidence.quote.trim() !== f.content ? (
                          <p className="text-xs break-words text-(--muted)">
                            From the line: {f.evidence.quote}
                          </p>
                        ) : null}
                        {other ? (
                          <p className="break-words text-(--wait)">
                            Confirmed until now: {other.existing}
                          </p>
                        ) : null}
                      </div>
                      <div className="flex gap-4">
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void confirm([f])}
                          className={small}
                        >
                          {other ? "Use the new one" : "Confirm"}
                          <span className="sr-only">: {f.content}</span>
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void change(async () => void (await rejectFact(tenantId, f.id)))
                          }
                          className={`${small} text-(--muted)`}
                        >
                          {other ? "Keep the old one" : "Reject"}
                          <span className="sr-only">: {f.content}</span>
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            </section>
          ) : null}
          {confirmed.length > 0 ? (
            <section aria-labelledby="confirmed" className="flex flex-col gap-3">
              <h2 id="confirmed" className="font-medium">
                Confirmed facts ({confirmed.length})
              </h2>
              <ul className="divide-y divide-(--line) border-y border-(--line)">
                {confirmed.map((f) => (
                  <li key={f.id} className="flex items-baseline justify-between gap-6 py-3 text-sm">
                    <span className="min-w-0 break-words">{f.content}</span>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() =>
                        void change(async () => void (await stopUsing(tenantId, f.id)))
                      }
                      className={`${small} text-(--muted)`}
                    >
                      Stop using
                      <span className="sr-only">: {f.content}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          ) : gone ? (
            <p className="text-sm text-(--muted)">No facts from it are in use.</p>
          ) : null}
          {text !== null ? (
            <section aria-labelledby="text" className="flex flex-col gap-3">
              <h2 id="text" className="font-medium">
                Text
              </h2>
              <pre className="rounded-xl border border-(--line) bg-(--surface) p-4 font-sans text-sm leading-6 break-words whitespace-pre-wrap">
                {text}
              </pre>
            </section>
          ) : null}
        </>
      )}
    </main>
  );
}

"use client";

import { useEffect, useState } from "react";

import { useGuard } from "@/components/use-guard";
import { ApiError } from "@/lib/api/client";
import {
  outcomeText,
  recordable,
  settled,
  type DraftOutcome,
  type UnresolvedDraft,
} from "@/lib/api/draft-view";
import { confirmDraft, listUnresolvedDrafts, lookupDraft } from "@/lib/api/drafts";

const button =
  "rounded-md border border-neutral-300 px-3 py-1 text-sm disabled:opacity-50 dark:border-neutral-700";

/** Owner only (anyone else gets nothing here): drafts that may or may not exist in the mailbox. */
export function UnresolvedDrafts({ tenantId }: { tenantId: string }) {
  const { explain } = useGuard();
  const [items, setItems] = useState<UnresolvedDraft[]>([]);
  const [answers, setAnswers] = useState<Record<string, DraftOutcome>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listUnresolvedDrafts(tenantId)
      .then(setItems)
      .catch((e: unknown) => {
        if (e instanceof ApiError && e.status === 403) return; // not the owner: no section
        setError(explain(e, "Could not load the unresolved drafts."));
      });
  }, [tenantId, explain]);

  async function run(eventId: string, call: () => Promise<DraftOutcome>) {
    setBusy(eventId);
    setError(null);
    try {
      const answer = await call();
      setAnswers((a) => ({ ...a, [eventId]: answer }));
    } catch (e) {
      setError(explain(e, "That did not work. Nothing was changed."));
    } finally {
      setBusy(null);
    }
  }

  if (!items.length && !error) return null;
  return (
    <section className="flex flex-col gap-3">
      <h2 className="text-lg font-semibold">Drafts that need your check</h2>
      <p className="text-sm text-neutral-600 dark:text-neutral-400">
        An attempt to save a draft ended without a clear answer. Check the mailbox, then record the
        draft only if it is the one shown. Nothing here creates, deletes or sends mail.
      </p>
      {error && (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {error}
        </p>
      )}
      <ul className="flex flex-col gap-2">
        {items.map((d) => {
          const answer = answers[d.event_id];
          const draft = recordable(answer);
          return (
            <li
              key={d.event_id}
              className="flex flex-col gap-1 rounded-lg border border-neutral-300 px-4 py-3 dark:border-neutral-700"
            >
              <span className="font-medium break-words">{d.subject || "(no subject)"}</span>
              <span className="text-sm break-words text-neutral-600 dark:text-neutral-400">
                From {d.sender} to {d.mailbox} ·{" "}
                {d.state === "uncertain" ? "outcome unknown" : "attempt not finished"} ·{" "}
                {new Date(d.updated_at).toLocaleString()}
              </span>
              <span className="text-xs break-all text-neutral-500">
                Thread {d.thread_id} · task {d.task_id} · connection {d.connection_id}
              </span>
              {answer && <p className="text-sm break-words">{outcomeText(answer)}</p>}
              {!(answer && settled(answer)) && (
                <div className="flex gap-2">
                  <button
                    type="button"
                    className={button}
                    disabled={busy !== null}
                    onClick={() => run(d.event_id, () => lookupDraft(tenantId, d.event_id))}
                  >
                    Check mailbox
                  </button>
                  {draft && (
                    <button
                      type="button"
                      className={button}
                      disabled={busy !== null}
                      onClick={() =>
                        run(d.event_id, () => confirmDraft(tenantId, d.event_id, draft))
                      }
                    >
                      Record this draft
                    </button>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

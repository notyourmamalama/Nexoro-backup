"use client";

import { useEffect, useState } from "react";

import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import { activityRows, picturesNote } from "@/lib/api/task-view";
import {
  deleteTaskPictures,
  getTaskPicture,
  listTaskPictures,
  type TaskEvent,
  type TaskPictures,
} from "@/lib/api/tasks";

const BUTTON = "self-start rounded-md border px-3 py-1 text-sm disabled:opacity-50";

function Picture({ load, alt }: { load: () => Promise<Blob>; alt: string }) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let made: string | null = null;
    let off = false;
    load()
      .then((blob) => {
        if (off) return;
        made = URL.createObjectURL(blob);
        setUrl(made);
      })
      .catch(() => !off && setFailed(true));
    return () => {
      off = true;
      if (made) URL.revokeObjectURL(made);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- one stored picture never changes
  }, []);
  if (failed) return <p className="text-neutral-500">This picture could not be loaded.</p>;
  if (!url) return <p className="text-neutral-500">Loading the picture…</p>;
  return (
    // eslint-disable-next-line @next/next/no-img-element -- a private, in-memory picture
    <img
      src={url}
      alt={alt}
      className="w-full max-w-lg rounded-md border border-neutral-300 dark:border-neutral-700"
    />
  );
}

/** What happened in a task, in order, with the kept pictures of its computer beside the matching lines. */
export function TaskActivity({
  tenantId,
  taskId,
  events,
}: {
  tenantId: string;
  taskId: string;
  events: TaskEvent[];
}) {
  const { me } = useOffice();
  const { explain } = useGuard();
  const [kept, setKept] = useState<TaskPictures | null>(null);
  const [open, setOpen] = useState(false);
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const role = me?.memberships.find((m) => m.tenant_id === tenantId)?.role;
  const worked = events.some((e) => e.type === "agent.action");
  const newest = events.length;

  useEffect(() => {
    if (!worked) return;
    let off = false;
    listTaskPictures(tenantId, taskId)
      .then((found) => !off && setKept(found))
      .catch(() => !off && setKept(null)); // switched off, or not for this role: the lines are enough
    return () => {
      off = true;
    };
  }, [tenantId, taskId, worked, newest]);

  async function remove() {
    setBusy(true);
    setProblem(null);
    try {
      await deleteTaskPictures(tenantId, taskId);
      setKept((k) => k && { ...k, pictures: [], missing: 0 });
      setAsking(false);
    } catch (e) {
      setProblem(explain(e, "The pictures could not be deleted.") ?? null);
    } finally {
      setBusy(false);
    }
  }

  const pictures = kept?.pictures ?? [];
  const note = kept ? picturesNote(kept, events) : null;
  return (
    <section aria-label="Activity" className="flex flex-col gap-2">
      <h2 className="font-medium">Activity</h2>
      {note ? <p className="text-sm text-neutral-500">{note}</p> : null}
      {pictures.length > 0 ? (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <button
            type="button"
            aria-expanded={open}
            onClick={() => setOpen(!open)}
            className={`${BUTTON} border-neutral-400`}
          >
            {open ? "Hide pictures" : `Show pictures (${pictures.length})`}
          </button>
          {role !== "owner" ? null : asking ? (
            <>
              <p role="status">Delete these pictures for good? The lines below stay.</p>
              <button
                type="button"
                disabled={busy}
                onClick={() => void remove()}
                className={`${BUTTON} border-red-700 bg-red-700 text-white hover:bg-red-800`}
              >
                {busy ? "Deleting…" : "Yes, delete them"}
              </button>
              <button
                type="button"
                autoFocus
                disabled={busy}
                onClick={() => setAsking(false)}
                className={`${BUTTON} border-neutral-400`}
              >
                Keep them
              </button>
            </>
          ) : (
            <button
              type="button"
              onClick={() => setAsking(true)}
              className={`${BUTTON} border-neutral-400 text-red-700 dark:text-red-400`}
            >
              Delete pictures
            </button>
          )}
        </div>
      ) : null}
      {problem ? (
        <p role="alert" className="text-sm text-red-700 dark:text-red-400">
          {problem}
        </p>
      ) : null}
      <ol className="flex flex-col gap-1 text-sm">
        {activityRows(events, open ? pictures : []).map((r) => (
          <li key={r.key} className="flex flex-col gap-x-3 sm:flex-row">
            <time className="w-44 shrink-0 text-neutral-500" dateTime={r.when}>
              {new Date(r.when).toLocaleString()}
            </time>
            {r.picture ? (
              <div className="flex min-w-0 flex-1 flex-col gap-1 pb-2">
                <span>{r.what}</span>
                <Picture load={() => getTaskPicture(tenantId, taskId, r.key)} alt={r.what} />
              </div>
            ) : (
              <span className="min-w-0 break-words">{r.what}</span>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}

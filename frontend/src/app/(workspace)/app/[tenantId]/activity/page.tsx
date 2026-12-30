"use client";

import Link from "next/link";
import { useState } from "react";

import { useOffice } from "@/components/office-provider";
import { TASK_ROWS } from "@/lib/api/dashboard";
import { activity } from "@/lib/api/office";

const STEP = 40;

/** What the office has been doing, newest first: requests, hand-overs and outcomes. */
export default function ActivityPage() {
  const { tenantId, tasks, agents } = useOffice();
  const [shown, setShown] = useState(STEP);
  const rows =
    tasks.state === "ok" ? activity(tasks.data, agents.state === "ok" ? agents.data : []) : [];

  return (
    <main className="arrive mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <header className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">Activity</h1>
        <p className="text-sm text-(--muted)">
          Requests, hand-overs and outcomes across your office, newest first.
        </p>
      </header>
      {tasks.state === "loading" ? (
        <p className="text-sm text-(--muted)">Loading…</p>
      ) : tasks.state === "error" ? (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {tasks.message}
        </p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-(--muted)">
          Nothing has happened yet. Ask your Lead Agent for something to get started.
        </p>
      ) : (
        <>
          <ol className="ml-1 flex flex-col border-l border-(--wire)">
            {rows.slice(0, shown).map((r) => (
              <li key={r.key} className="reveal relative pb-6 pl-6 text-sm">
                <span
                  aria-hidden
                  className="absolute top-1.5 -left-[4.5px] size-2 rounded-full bg-(--wire)"
                />
                <p>
                  <span className="font-medium">{r.who}</span> {r.what}
                </p>
                <Link
                  href={`/app/${tenantId}/tasks/${r.taskId}`}
                  className="block truncate text-(--accent) underline-offset-4 hover:underline"
                >
                  {r.title}
                </Link>
                <time dateTime={r.at} className="text-xs text-(--muted)">
                  {new Date(r.at).toLocaleString()}
                </time>
              </li>
            ))}
          </ol>
          {rows.length > shown ? (
            <button
              type="button"
              onClick={() => setShown(shown + STEP)}
              className="cursor-pointer self-start rounded-xl border border-(--line) px-4 py-2 text-sm hover:bg-neutral-100"
            >
              Show more
            </button>
          ) : null}
          {tasks.data.length >= TASK_ROWS ? (
            <p className="text-xs text-(--muted)">
              Covers the newest {TASK_ROWS} task records.{" "}
              <Link href={`/app/${tenantId}/tasks`} className="underline">
                Task history
              </Link>{" "}
              has the rest.
            </p>
          ) : null}
        </>
      )}
    </main>
  );
}

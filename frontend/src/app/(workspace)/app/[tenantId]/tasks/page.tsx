"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState } from "react";

import { useGuard } from "@/components/use-guard";
import { listAgents, type Agent } from "@/lib/api/nexoro";
import {
  isActive,
  isCustomerTask,
  lastChange,
  matchesFilter,
  newestFirst,
  STATUS_LABEL,
  TASK_FILTERS,
} from "@/lib/api/task-view";
import { listTasks, type Task } from "@/lib/api/tasks";

const TONE: Record<string, string> = {
  failed: "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300",
  completed: "bg-green-100 text-green-800 dark:bg-green-950 dark:text-green-300",
  awaiting_approval: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300",
};
const NEUTRAL = "bg-neutral-100 text-neutral-700 dark:bg-neutral-800 dark:text-neutral-300";

/** The customer's task history: what their agents were asked to do and where each task stands. */
function Tasks() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { explain } = useGuard();
  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<string>("all");

  useEffect(() => {
    let off = false;
    const load = () =>
      Promise.all([listTasks(tenantId), listAgents(tenantId)])
        .then(([t, a]) => {
          if (off) return;
          setTasks(t);
          setAgents(a);
          setError(null);
        })
        .catch((e: unknown) => {
          if (!off) setError(explain(e, "Could not load your tasks."));
        });
    void load();
    const timer = setInterval(() => void load(), 5000); // plain polling, like the chat
    return () => {
      off = true;
      clearInterval(timer);
    };
  }, [tenantId, explain]);

  const names = useMemo(() => new Map(agents.map((a) => [a.id, a.name])), [agents]);
  const mine = (tasks ?? []).filter(isCustomerTask);
  const shown = mine.filter((t) => matchesFilter(t, filter)).sort(newestFirst);

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <Link href={`/app/${tenantId}`} className="text-sm underline">
        ← Your workspace
      </Link>
      <h1 className="text-2xl font-semibold tracking-tight">Task history</h1>
      <p className="text-sm text-neutral-600 dark:text-neutral-400">
        Everything your agents were asked to do, and where it stands. Open a task to see its result.
      </p>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Filter tasks">
        {TASK_FILTERS.map(([key, label]) => (
          <button
            key={key}
            type="button"
            aria-pressed={filter === key}
            onClick={() => setFilter(key)}
            className={`rounded-full border px-3 py-1 text-xs ${filter === key ? "border-neutral-900 bg-neutral-900 text-white dark:border-neutral-100 dark:bg-neutral-100 dark:text-neutral-900" : "border-neutral-300 dark:border-neutral-700"}`}
          >
            {label}
          </button>
        ))}
      </div>
      {error ? (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {error}
        </p>
      ) : tasks === null ? (
        <p className="text-sm text-neutral-500">Loading…</p>
      ) : shown.length === 0 ? (
        <p className="text-sm text-neutral-500">
          {mine.length === 0
            ? "No tasks yet. Ask your Lead Agent for something from your workspace and it will appear here."
            : "No tasks match this filter."}
        </p>
      ) : (
        <ul className="flex flex-col gap-2">
          {shown.map((t) => (
            <li key={t.id}>
              <Link
                href={`/app/${tenantId}/tasks/${t.id}`}
                className="flex flex-col gap-1 rounded-lg border border-neutral-300 px-4 py-3 hover:bg-neutral-50 dark:border-neutral-700 dark:hover:bg-neutral-900"
              >
                <span className="flex items-center justify-between gap-3">
                  <span className="font-medium">{t.title}</span>
                  <span
                    className={`shrink-0 rounded-full px-2 py-0.5 text-xs ${TONE[t.status] ?? NEUTRAL}`}
                  >
                    {STATUS_LABEL[t.status]}
                  </span>
                </span>
                {t.description ? (
                  <span className="line-clamp-2 text-sm text-neutral-600 dark:text-neutral-400">
                    {t.description}
                  </span>
                ) : null}
                <span className="text-xs text-neutral-500">
                  {t.agent_id ? (names.get(t.agent_id) ?? "An agent") : "Not assigned yet"} ·
                  started {new Date(t.created_at).toLocaleString()} ·{" "}
                  {isActive(t.status) ? "updated" : "finished"}{" "}
                  {new Date(lastChange(t)).toLocaleString()}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </main>
  );
}

export default function TasksPage() {
  return (
    <Suspense fallback={<p className="p-8 text-neutral-500">Loading…</p>}>
      <Tasks />
    </Suspense>
  );
}

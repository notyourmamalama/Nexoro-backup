"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { FileCard } from "@/components/attachments";
import { StopTask } from "@/components/stop-task";
import { useGuard } from "@/components/use-guard";
import type { FileInfo } from "@/lib/api/files";
import { getProgress, listAgents, listFiles, type Agent, type TaskResult } from "@/lib/api/nexoro";
import { listReplies } from "@/lib/api/replies";
import { listState, type ReplyProposal } from "@/lib/api/reply-view";
import {
  activityRows,
  failureText,
  isActive,
  lastChange,
  orderedSteps,
  plainTitle,
  relatedProposals,
  STATUS_LABEL,
  stepLabel,
  goalText,
  intendedAgent,
} from "@/lib/api/task-view";
import {
  assignTask,
  getTask,
  getTaskResult,
  listTaskEvents,
  listTaskSteps,
  type Step,
  type Task,
  type TaskEvent,
} from "@/lib/api/tasks";
import { deliverables, needsApproval } from "@/lib/api/timeline";

const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : "—");

/** One task: what was asked, who did it, how it ended, the result, and any email it prepared. */
function TaskDetail() {
  const { tenantId, taskId } = useParams<{ tenantId: string; taskId: string }>();
  const { explain } = useGuard();
  const [task, setTask] = useState<Task | null>(null);
  const [result, setResult] = useState<TaskResult | null>(null);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [all, setAll] = useState<ReplyProposal[]>([]);
  const [steps, setSteps] = useState<Step[]>([]);
  const [events, setEvents] = useState<TaskEvent[]>([]);
  const [files, setFiles] = useState<FileInfo[]>([]);
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);

  useEffect(() => {
    let off = false;
    const load = async () => {
      try {
        const [t, r, a, p, st, ev, progress] = await Promise.all([
          getTask(tenantId, taskId),
          getTaskResult(tenantId, taskId),
          listAgents(tenantId),
          listReplies(tenantId).catch(() => [] as ReplyProposal[]), // a role that may not read proposals still sees the task
          listTaskSteps(tenantId, taskId),
          listTaskEvents(tenantId, taskId),
          getProgress(tenantId, taskId),
        ]);
        const made = t.conversation_id
          ? deliverables(progress, await listFiles(tenantId, t.conversation_id))
          : [];
        if (off) return;
        setFiles(made);
        setWaiting(needsApproval(progress));
        setTask(t);
        setResult(r);
        setAgents(a);
        setAll(p);
        setSteps(st);
        setEvents(ev);
        setError(null);
      } catch (e) {
        if (!off) setError(explain(e, "Could not load this task."));
      }
    };
    void load();
    const timer = setInterval(() => void load(), 5000);
    return () => {
      off = true;
      clearInterval(timer);
    };
  }, [tenantId, taskId, explain]);

  const name = (id: string | null) => agents.find((a) => a.id === id)?.name ?? "An agent";
  const emails = relatedProposals(taskId, all);
  const starter = task ? intendedAgent(task, agents) : null;

  async function start(agentId: string) {
    setStarting(true);
    setStartError(null);
    try {
      setTask(await assignTask(tenantId, taskId, agentId));
    } catch (e) {
      setStartError(explain(e, "Could not start this task.") ?? null);
    } finally {
      setStarting(false);
    }
  }

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <Link href={`/app/${tenantId}/tasks`} className="text-sm underline">
        ← Task history
      </Link>
      {error ? (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {error}
        </p>
      ) : task === null || result === null ? (
        <p className="text-sm text-neutral-500">Loading…</p>
      ) : (
        <>
          <header className="flex flex-col gap-1">
            <h1 className="text-2xl font-semibold tracking-tight">{plainTitle(task.title)}</h1>
            <p className="text-sm text-neutral-600 dark:text-neutral-400">
              {STATUS_LABEL[task.status]}
            </p>
            {isActive(task.status) ? (
              <StopTask tenantId={tenantId} taskId={taskId} onStopped={setTask} />
            ) : null}
          </header>
          <dl className="grid grid-cols-[8rem_1fr] gap-x-3 gap-y-1 text-sm">
            <dt className="text-neutral-500">Goal</dt>
            <dd
              tabIndex={0}
              aria-label="Goal"
              className="max-h-48 min-w-0 overflow-y-auto break-words whitespace-pre-wrap"
            >
              {goalText(task, steps)}
            </dd>
            <dt className="text-neutral-500">Assigned to</dt>
            <dd>{task.agent_id ? name(task.agent_id) : "Not assigned yet"}</dd>
            <dt className="text-neutral-500">Started</dt>
            <dd>{when(task.created_at)}</dd>
            <dt className="text-neutral-500">
              {isActive(task.status) ? "Last update" : "Finished"}
            </dt>
            <dd>{when(lastChange(task))}</dd>
          </dl>

          {starter ? (
            <div className="flex flex-col gap-2 text-sm">
              <p className="text-neutral-600 dark:text-neutral-400">
                {starter.name} will prepare a draft for you to review. Nothing is sent.
              </p>
              <button
                type="button"
                disabled={starting}
                onClick={() => void start(starter.id)}
                className="self-start rounded-md border border-neutral-400 px-3 py-1 disabled:opacity-50"
              >
                Have {starter.name} prepare this draft
              </button>
              {startError ? (
                <p role="alert" className="text-red-700 dark:text-red-400">
                  {startError}
                </p>
              ) : null}
            </div>
          ) : null}

          {task.status === "failed" || task.status === "cancelled" ? (
            <p
              role="status"
              className="rounded-md border border-red-300 p-3 text-sm text-red-800 dark:border-red-900 dark:text-red-300"
            >
              {task.status === "cancelled"
                ? "This task was cancelled."
                : failureText(task.error_code)}
            </p>
          ) : null}
          {waiting ? (
            <p
              role="status"
              className="rounded-md border border-amber-300 p-3 text-sm text-amber-800 dark:border-amber-900 dark:text-amber-300"
            >
              This task is waiting for a person to approve an action.{" "}
              <Link href={`/app/${tenantId}/approvals`} className="underline">
                Review pending approvals
              </Link>
            </p>
          ) : null}

          <section aria-label="Result" className="flex flex-col gap-2">
            <h2 className="font-medium">Result</h2>
            {result.answer ? (
              <pre className="rounded-lg border border-neutral-300 p-4 font-sans text-sm whitespace-pre-wrap dark:border-neutral-700">
                {result.answer}
              </pre>
            ) : (
              <p className="text-sm text-neutral-500">
                {result.state === "pending"
                  ? "No result yet. This page updates by itself."
                  : "This task produced no written result."}
              </p>
            )}
            {result.children.length > 0 ? (
              <ul className="flex flex-col gap-2">
                {result.children.map((c) => (
                  <li
                    key={c.task_id}
                    className="rounded-lg border border-neutral-200 p-3 text-sm dark:border-neutral-800"
                  >
                    <span className="font-medium">{c.agent_name ?? "Specialist"}</span>
                    <span className="text-neutral-500">
                      {" "}
                      · {c.title} · {STATUS_LABEL[c.status]}
                    </span>
                    {c.text ? <p className="mt-1 whitespace-pre-wrap">{c.text}</p> : null}
                  </li>
                ))}
              </ul>
            ) : null}
          </section>

          {files.length > 0 ? (
            <section aria-label="Files" className="flex flex-col gap-2">
              <h2 className="font-medium">Files produced</h2>
              {files.map((f) => (
                <FileCard key={f.id} file={f} tenantId={tenantId} />
              ))}
            </section>
          ) : null}

          {steps.length > 0 ? (
            <section aria-label="Steps" className="flex flex-col gap-2">
              <h2 className="font-medium">Steps</h2>
              <ol className="flex flex-col gap-1 text-sm">
                {orderedSteps(steps).map((s) => (
                  <li key={s.id} className="flex justify-between gap-3">
                    <span>{s.title}</span>
                    <span className="text-neutral-500">{stepLabel(s.status)}</span>
                  </li>
                ))}
              </ol>
            </section>
          ) : null}

          <section aria-label="Activity" className="flex flex-col gap-2">
            <h2 className="font-medium">Activity</h2>
            <ol className="flex flex-col gap-1 text-sm">
              {activityRows(events).map((r, i) => (
                <li key={`${r.when}-${i}`} className="flex gap-3">
                  <time className="w-44 shrink-0 text-neutral-500" dateTime={r.when}>
                    {new Date(r.when).toLocaleString()}
                  </time>
                  <span>{r.what}</span>
                </li>
              ))}
            </ol>
          </section>

          {emails.length > 0 ? (
            <section aria-label="Emails" className="flex flex-col gap-2">
              <h2 className="font-medium">Emails prepared by this task</h2>
              <ul className="flex flex-col gap-2">
                {emails.map((p) => (
                  <li key={p.id}>
                    <Link
                      href={`/app/${tenantId}/replies/${p.id}`}
                      className="flex flex-col rounded-lg border border-neutral-300 px-4 py-3 hover:bg-neutral-50 dark:border-neutral-700 dark:hover:bg-neutral-900"
                    >
                      <span className="font-medium">{p.subject}</span>
                      <span className="text-sm text-neutral-600 dark:text-neutral-400">
                        To {p.recipient} · {listState(p, all)}
                      </span>
                    </Link>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
        </>
      )}
    </main>
  );
}

export default function TaskDetailPage() {
  return (
    <Suspense fallback={<p className="p-8 text-neutral-500">Loading…</p>}>
      <TaskDetail />
    </Suspense>
  );
}

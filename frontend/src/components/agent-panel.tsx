"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { AgentMark, StatusLine } from "@/components/agent-mark";
import { Icon } from "@/components/icon";
import { useOffice, usePoll } from "@/components/office-provider";
import { TurnProgress } from "@/components/turn-progress";
import { useGuard } from "@/components/use-guard";
import { builtinCapabilities, toActivity } from "@/lib/api/agents";
import { listTasks as listAgentTasks } from "@/lib/api/agents-api";
import type { Agent, TaskResult } from "@/lib/api/nexoro";
import { currentTask, officeStatus } from "@/lib/api/office";
import { failureText, isActive, plainTitle, STATUS_LABEL } from "@/lib/api/task-view";
import { getTaskResult } from "@/lib/api/tasks";

/** Who one agent is, what it is doing now, and what it has produced. A native modal dialog: focus stays inside,
 * Escape closes it, and focus returns to the agent. */
export function AgentPanel({
  agent,
  open,
  onClose,
}: {
  agent: Agent | undefined;
  open: boolean;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const shown = open && agent !== undefined;
  useEffect(() => {
    const d = dialog.current;
    if (shown && !d?.open) d?.showModal();
    if (!shown) d?.close();
  }, [shown]);
  useEffect(() => {
    const d = dialog.current;
    return () => d?.close(); // Next keeps a page that is left: an open dialog there would block the next one
  }, []);

  return (
    <dialog
      ref={dialog}
      onClose={onClose}
      onClick={(e) => {
        const at = e.target as Element;
        if (at === e.currentTarget || at.closest("a")) e.currentTarget.close();
      }}
      aria-labelledby="agent-panel-name"
      className="fixed inset-y-0 right-0 left-auto m-0 h-dvh max-h-none w-full max-w-md overflow-y-auto overscroll-contain border-l border-(--line) bg-(--surface) shadow-(--lift) [--from:24px_0]"
    >
      {agent ? <Panel key={agent.id} agent={agent} open={shown} /> : null}
    </dialog>
  );
}

function Heading({ children }: { children: React.ReactNode }) {
  return <h3 className="mb-2 text-sm font-medium">{children}</h3>;
}

function Panel({ agent, open }: { agent: Agent; open: boolean }) {
  const { tenantId, agents, tasks } = useOffice();
  const { signedOut } = useGuard();
  const load = useCallback(
    () => listAgentTasks(tenantId, { agent_id: agent.id, limit: 20 }),
    [tenantId, agent.id],
  );
  const work = usePoll(load, "This agent's work could not be loaded.", 5000, { on: open });

  const all = tasks.state === "ok" ? tasks.data : null;
  const now = all ? currentTask(all, agent.id) : null;
  const names = new Map(agents.state === "ok" ? agents.data.map((a) => [a.id, a.name]) : []);
  const past = work.state === "ok" ? toActivity(work.data).filter((t) => t.id !== now?.id) : [];

  return (
    <div className="flex min-h-full flex-col gap-8 p-6">
      <header className="flex items-start gap-4">
        <AgentMark agent={agent} size={64} />
        <div className="min-w-0 flex-1">
          <h2 id="agent-panel-name" className="text-xl font-semibold tracking-tight">
            {agent.name}
          </h2>
          <p className="text-sm text-(--muted)">
            {agent.role || (agent.coordinator ? "Lead Agent" : "Specialist")}
          </p>
          <p className="mt-2">
            <StatusLine status={officeStatus(agent, all)} />
          </p>
        </div>
        <button
          type="button"
          aria-label="Close"
          onClick={(e) => e.currentTarget.closest("dialog")?.close()}
          className="-m-2 rounded-lg p-2 text-(--muted) transition-colors hover:text-(--ink)"
        >
          <Icon name="close" />
        </button>
      </header>

      <section>
        <Heading>Working on now</Heading>
        {all === null ? (
          <p className="text-sm text-(--muted)">
            {tasks.state === "error" ? tasks.message : "Loading…"}
          </p>
        ) : now ? (
          <>
            <p className="mb-2 text-sm">
              {plainTitle(now.title)}{" "}
              <span className="text-(--muted)">· {STATUS_LABEL[now.status]}</span>
            </p>
            {open ? (
              <TurnProgress
                tenantId={tenantId}
                taskId={now.parent_task_id ?? now.id}
                onSignedOut={signedOut}
              />
            ) : null}
          </>
        ) : (
          <p className="text-sm text-(--muted)">
            {agent.enabled ? "Nothing right now." : "This agent is switched off."}
          </p>
        )}
      </section>

      <section>
        <Heading>Recent work</Heading>
        {work.state === "loading" ? (
          <p className="text-sm text-(--muted)">Loading…</p>
        ) : work.state === "error" ? (
          <p role="alert" className="text-sm text-red-700 dark:text-red-400">
            {work.message}
          </p>
        ) : past.length === 0 ? (
          <p className="text-sm text-(--muted)">No finished work yet.</p>
        ) : (
          <ul className="divide-y divide-(--line)">
            {past.slice(0, 6).map((t) => (
              <li key={t.id} className="py-3 text-sm first:pt-0">
                <p>{plainTitle(t.title)}</p>
                <p className="text-xs text-(--muted)">
                  {STATUS_LABEL[t.status]}
                  {t.title.startsWith("Consolidate: ") ? " · combined the team's results" : ""}
                  {t.delegated_by_agent_id
                    ? ` · from ${names.get(t.delegated_by_agent_id) ?? "another agent"}`
                    : ""}{" "}
                  · {new Date(t.completed_at ?? t.created_at).toLocaleString()}
                </p>
                <Result tenantId={tenantId} taskId={t.id} ready={!isActive(t.status)} />
              </li>
            ))}
          </ul>
        )}
      </section>

      <section>
        <Heading>Role and responsibilities</Heading>
        <p className="mb-3 text-sm text-(--muted)">{agent.description || "No description yet."}</p>
        <ul className="flex flex-col gap-2 text-sm">
          {builtinCapabilities(agent).map((c) => (
            <li key={c.id}>
              {c.label}
              <span className="block text-xs text-(--muted)">{c.detail}</span>
            </li>
          ))}
        </ul>
        {agent.instructions ? (
          <details className="mt-3 text-sm">
            <summary className="cursor-pointer">Instructions it follows</summary>
            <p className="mt-2 text-xs whitespace-pre-wrap text-(--muted)">{agent.instructions}</p>
          </details>
        ) : null}
      </section>

      <Link
        href={`/app/${tenantId}/team/${agent.id}`}
        className="mt-auto rounded-xl border border-(--line) px-4 py-2.5 text-center text-sm transition-colors hover:bg-(--accent-soft)"
      >
        Skills, permissions and full history
      </Link>
    </div>
  );
}

/** What a finished task produced, read only when asked for. */
function Result({ tenantId, taskId, ready }: { tenantId: string; taskId: string; ready: boolean }) {
  const { explain } = useGuard();
  const [result, setResult] = useState<TaskResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState(false);

  async function toggle() {
    setOpen(!open);
    if (open || result) return;
    setError(null);
    try {
      setResult(await getTaskResult(tenantId, taskId));
    } catch (e) {
      setError(explain(e, "The result could not be loaded."));
    }
  }

  return (
    <>
      <p className="mt-1 flex gap-4 text-xs">
        {ready ? (
          <button
            type="button"
            aria-expanded={open}
            onClick={() => void toggle()}
            className="cursor-pointer text-(--accent) underline-offset-2 hover:underline"
          >
            {open ? "Hide result" : "View result"}
          </button>
        ) : null}
        <Link
          href={`/app/${tenantId}/tasks/${taskId}`}
          className="text-(--accent) underline-offset-2 hover:underline"
        >
          Open task
        </Link>
      </p>
      {open ? (
        <div className="arrive mt-2 max-h-64 overflow-y-auto rounded-xl bg-neutral-50 p-3 text-xs whitespace-pre-wrap">
          {error ??
            (result === null
              ? "Loading…"
              : (result.answer ??
                (result.state === "failed"
                  ? failureText(result.error_code)
                  : "This task produced no written result.")))}
        </div>
      ) : null}
    </>
  );
}

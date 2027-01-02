"use client";

import Link from "next/link";
import {
  addTransitionType,
  startTransition,
  useCallback,
  useEffect,
  useRef,
  useState,
  ViewTransition,
} from "react";

import { AgentChat } from "@/components/agent-chat";
import { AgentMark, StatusLine } from "@/components/agent-mark";
import { AnswerText } from "@/components/answer-text";
import { Icon } from "@/components/icon";
import { LiveScreen, ScreenFrame } from "@/components/live-screen";
import { useOffice, usePoll } from "@/components/office-provider";
import { TurnProgress } from "@/components/turn-progress";
import { useGuard } from "@/components/use-guard";
import { builtinCapabilities, toActivity } from "@/lib/api/agents";
import { listTasks as listAgentTasks } from "@/lib/api/agents-api";
import type { Agent, TaskResult } from "@/lib/api/nexoro";
import { currentTask, neighbour, officeStatus, onDesktop } from "@/lib/api/office";
import { failureText, isActive, plainTitle, STATUS_LABEL } from "@/lib/api/task-view";
import { getTaskResult } from "@/lib/api/tasks";

/** One agent, full screen: who it is on the left, its screen in the middle, the chat with it on the right, and arrows
 * to the next one. A native modal dialog: focus stays inside, Escape closes it, and focus returns to the agent. */
export function AgentPanel({
  agent,
  team,
  open,
  onSelect,
  onClose,
}: {
  agent: Agent | undefined;
  /** everyone the arrows go through, in the order of the office */
  team: Agent[];
  open: boolean;
  onSelect: (id: string) => void;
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

  const go = (to: Agent, direction: "agent-next" | "agent-previous") =>
    startTransition(() => {
      addTransitionType(direction);
      onSelect(to.id);
    });
  const previous = agent ? neighbour(team, agent.id, -1) : null;
  const next = agent ? neighbour(team, agent.id, 1) : null;

  return (
    <dialog
      ref={dialog}
      onClose={onClose}
      onClick={(e) => {
        if ((e.target as Element).closest("a")) e.currentTarget.close(); // it leads to another page
      }}
      aria-labelledby="agent-panel-name"
      className="fixed inset-0 m-0 h-dvh max-h-none w-full max-w-none overflow-y-auto overscroll-contain bg-linear-to-b from-(--accent-soft) to-(--surface) to-60% [--from:0_12px] lg:overflow-hidden"
    >
      {agent ? (
        <div className="stage relative grid min-h-full grid-cols-1 gap-4 p-4 lg:h-full lg:grid-cols-[17rem_minmax(0,1fr)_21rem] lg:grid-rows-[auto_minmax(0,1fr)] lg:gap-x-5">
          <button
            type="button"
            aria-label="Close"
            onClick={() => dialog.current?.close()}
            className="absolute top-4 left-4 z-10 grid size-11 place-items-center rounded-xl border border-(--line) bg-(--surface) text-(--muted) hover:text-(--ink)"
          >
            <Icon name="close" />
          </button>
          {/* the arrows stay where they are while the agents slide, so they can be pressed again */}
          {previous && next ? (
            <div className="pointer-events-none absolute inset-x-0 top-4 z-10 flex h-19 items-center justify-center gap-36 sm:gap-76 lg:right-[22.25rem] lg:left-[18.25rem]">
              <Arrow to={previous} icon="previous" onGo={() => go(previous, "agent-previous")} />
              <Arrow to={next} icon="next" onGo={() => go(next, "agent-next")} />
            </div>
          ) : null}
          <ViewTransition key={agent.id} enter={SLIDE} exit={SLIDE} default="none">
            <Panel agent={agent} open={shown} />
          </ViewTransition>
        </div>
      ) : null}
    </dialog>
  );
}

const SLIDE = { "agent-next": "agent-next", "agent-previous": "agent-previous", default: "none" };

function Arrow({ to, icon, onGo }: { to: Agent; icon: "previous" | "next"; onGo: () => void }) {
  return (
    <button
      type="button"
      aria-label={`${icon === "next" ? "Next" : "Previous"}: ${to.name}`}
      title={to.name}
      onClick={onGo}
      className="pointer-events-auto grid size-11 shrink-0 place-items-center rounded-full border border-(--line) bg-(--surface) text-(--muted) hover:border-(--accent) hover:text-(--accent)"
    >
      <Icon name={icon} />
    </button>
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
    <>
      <header className="mx-auto flex h-19 w-34 flex-col items-center justify-center text-center max-lg:pt-1 sm:w-72 lg:col-start-2 lg:row-start-1 lg:flex-row lg:gap-3 lg:text-left">
        <AgentMark agent={agent} size={52} />
        <div className="min-w-0 max-w-full">
          <h2
            id="agent-panel-name"
            className="truncate text-lg leading-tight font-semibold tracking-tight"
          >
            {agent.name}
          </h2>
          <p className="truncate text-xs text-(--muted) max-lg:hidden">
            {agent.role || (agent.coordinator ? "Lead Agent" : "Specialist")}
          </p>
          <StatusLine status={officeStatus(agent, all)} />
        </div>
      </header>

      <section aria-label="Screen" className="flex min-h-0 flex-col lg:col-start-2 lg:row-start-2">
        {open && now && onDesktop(now) ? (
          <LiveScreen key={now.id} tenantId={tenantId} taskId={now.id} onSignedOut={signedOut} />
        ) : (
          <ScreenFrame>
            {now?.status === "awaiting_approval" ? (
              <>
                {agent.name} is waiting for an approval.{" "}
                <Link href={`/app/${tenantId}/approvals`} className="text-(--accent) underline">
                  See what it asks
                </Link>
              </>
            ) : now?.status === "running" ? (
              `${agent.name} is working without a screen on this task.`
            ) : (
              `When ${agent.name} works on a computer, you see its screen here.`
            )}
          </ScreenFrame>
        )}
      </section>

      <div className="min-h-0 rounded-2xl border border-(--line) bg-(--surface) p-4 max-lg:h-[70dvh] lg:col-start-3 lg:row-span-2 lg:row-start-1">
        {open ? <AgentChat tenantId={tenantId} agent={agent} /> : null}
      </div>

      <aside
        aria-label="Info and settings"
        className="flex min-h-0 flex-col gap-6 overflow-y-auto overscroll-contain [scrollbar-width:thin] rounded-2xl border border-(--line) bg-(--surface) p-4 lg:col-start-1 lg:row-start-2"
      >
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
          <p className="mb-3 text-sm text-(--muted)">
            {agent.description || "No description yet."}
          </p>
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
              <p className="mt-2 text-xs whitespace-pre-wrap text-(--muted)">
                {agent.instructions}
              </p>
            </details>
          ) : null}
        </section>

        <Link
          href={`/app/${tenantId}/team/${agent.id}`}
          className="mt-auto rounded-xl border border-(--line) px-4 py-2.5 text-center text-sm transition-colors hover:bg-(--accent-soft)"
        >
          Settings, skills and full history
        </Link>
      </aside>
    </>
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
            (result === null ? (
              "Loading…"
            ) : result.answer !== null ? (
              <AnswerText text={result.answer} />
            ) : result.state === "failed" ? (
              failureText(result.error_code)
            ) : (
              "This task produced no written result."
            ))}
        </div>
      ) : null}
    </>
  );
}

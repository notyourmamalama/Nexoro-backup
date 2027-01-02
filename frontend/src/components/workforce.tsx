"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, ViewTransition } from "react";

import { AgentMark, StatusLine } from "@/components/agent-mark";
import { AgentPanel } from "@/components/agent-panel";
import { LoadError } from "@/components/load-error";
import { useOffice } from "@/components/office-provider";
import type { Agent } from "@/lib/api/nexoro";
import {
  connectors,
  currentTask,
  delegatedTo,
  officeStatus,
  workforce,
  type Worker,
} from "@/lib/api/office";
import { plainTitle } from "@/lib/api/task-view";
import type { Task } from "@/lib/api/tasks";

/** The Lead's and each specialist's place, measured from the page: the lines follow any number of agents and any
 * width. */
function useWires(key: string) {
  const stage = useRef<HTMLDivElement>(null);
  const [wires, setWires] = useState<Record<string, string>>({});
  useEffect(() => {
    const root = stage.current;
    if (!root) return;
    const measure = () => {
      const lead = root.querySelector("[data-lead]");
      if (!lead) return setWires({});
      const at = root.getBoundingClientRect();
      const top = lead.getBoundingClientRect();
      const anchors = [...root.querySelectorAll<HTMLElement>("[data-linked]")].map((el) => {
        const r = el.getBoundingClientRect();
        return {
          id: el.dataset.linked!,
          x: r.left + r.width / 2 - at.left,
          top: r.top - at.top,
          left: r.left - at.left,
          mid: r.top + r.height / 2 - at.top,
        };
      });
      setWires(
        connectors({ x: top.left + top.width / 2 - at.left, bottom: top.bottom - at.top }, anchors),
      );
    };
    const watch = new ResizeObserver(measure); // also reports once at the start
    watch.observe(root);
    return () => watch.disconnect();
  }, [key]);
  return { stage, wires };
}

/** The task in hand. Its line is always kept, so the office does not shift when work starts or ends. */
function Doing({ task }: { task: Task | null }) {
  return (
    <span className="block h-4 w-full text-xs text-(--muted)">
      {task ? (
        <span key={task.id} className="arrive block truncate" title={plainTitle(task.title)}>
          {plainTitle(task.title)}
        </span>
      ) : null}
    </span>
  );
}

function Specialist({
  worker,
  tasks,
  onOpen,
}: {
  worker: Worker;
  tasks: Task[] | null;
  onOpen: () => void;
}) {
  const { agent, manager, linked } = worker;
  const now = tasks ? currentTask(tasks, agent.id) : null;
  return (
    <button
      type="button"
      onClick={onOpen}
      aria-haspopup="dialog"
      className="group flex h-full w-full cursor-pointer items-start gap-4 rounded-2xl border border-transparent p-3 text-left transition duration-200 ease-(--ease) hover:-translate-y-0.5 hover:border-(--line) hover:bg-(--surface) hover:shadow-(--lift) sm:flex-col sm:items-center sm:gap-3 sm:p-4 sm:text-center"
    >
      <span data-linked={linked ? agent.id : undefined} className="rounded-full">
        <AgentMark agent={agent} size={56} />
      </span>
      <span className="flex min-w-0 flex-1 flex-col gap-1 sm:w-full sm:items-center">
        <span className="font-medium">{agent.name}</span>
        <span className="text-xs text-(--muted)">
          {agent.role || agent.description || "Specialist"}
        </span>
        {manager ? <span className="text-xs text-(--muted)">Reports to {manager}</span> : null}
        <span className="mt-1">
          <StatusLine status={officeStatus(agent, tasks)} />
        </span>
        <Doing task={now} />
      </span>
    </button>
  );
}

function Lead({
  agent,
  tasks,
  onOpen,
}: {
  agent: Agent;
  tasks: Task[] | null;
  onOpen: () => void;
}) {
  const now = tasks ? currentTask(tasks, agent.id) : null;
  return (
    <button
      type="button"
      data-lead
      data-testid={`agent-${agent.id}`}
      onClick={onOpen}
      aria-haspopup="dialog"
      className="flex w-full cursor-pointer items-center gap-4 rounded-3xl border border-(--line) bg-(--surface) p-4 text-left shadow-(--lift) transition duration-200 ease-(--ease) hover:-translate-y-0.5 sm:w-104 sm:p-5"
    >
      <AgentMark agent={agent} size={72} />
      <span className="flex min-w-0 flex-col gap-1">
        <span className="text-lg font-semibold tracking-tight">{agent.name}</span>
        <span
          key={now?.id}
          className="arrive line-clamp-2 text-sm text-(--muted)"
          title={now ? plainTitle(now.title) : undefined}
        >
          {now ? plainTitle(now.title) : agent.role || "Plans, delegates and reviews the work"}
        </span>
        <span className="mt-1">
          <StatusLine status={officeStatus(agent, tasks)} />
        </span>
      </span>
    </button>
  );
}

/** The client's AI office: the Lead Agent on top, its specialists beneath, joined by lines that light up when work is
 * handed over. Selecting anyone opens their panel. */
export function Workforce() {
  const { tenantId, agents, tasks: read, me } = useOffice();
  const viewer = me?.memberships.find((m) => m.tenant_id === tenantId)?.role === "viewer";
  const router = useRouter();
  const [selected, setSelected] = useState<string | null>(null);
  const [open, setOpen] = useState(false);

  const list = agents.state === "ok" ? agents.data : [];
  const tasks = read.state === "ok" ? read.data : null;
  const { lead, workers, retired } = workforce(list);
  const { stage, wires } = useWires([lead?.id, ...workers.map((w) => w.agent.id)].join());

  if (agents.state === "loading")
    return <p className="py-24 text-center text-sm text-(--muted)">Opening your office…</p>;
  if (agents.state === "error")
    return (
      <div className="grid justify-center py-24">
        <LoadError message={agents.message} />
      </div>
    );

  const show = (id: string) => {
    // the panel is for talking and following work, which a viewer may not do
    if (viewer) return router.push(`/app/${tenantId}/team/${id}`);
    setSelected(id);
    setOpen(true);
  };
  const busy = delegatedTo(tasks ?? []);
  const agent = list.find((a) => a.id === selected);

  return (
    <>
      <div ref={stage} className="relative flex flex-col items-center gap-10 sm:gap-14">
        <svg aria-hidden className="pointer-events-none absolute inset-0 size-full" fill="none">
          <g stroke="var(--wire)">
            {Object.entries(wires).map(([id, d]) => (
              <path key={id} d={d} />
            ))}
          </g>
          <g stroke="var(--accent)" strokeWidth={1.5}>
            {Object.entries(wires).map(([id, d]) =>
              busy.has(id) ? (
                <path key={id} d={d} pathLength={1} className="wire-active" data-handed={id} />
              ) : null,
            )}
          </g>
        </svg>

        {lead ? (
          <div className="relative w-full sm:w-auto">
            <Lead agent={lead} tasks={tasks} onOpen={() => show(lead.id)} />
          </div>
        ) : (
          <p className="rounded-3xl border border-dashed border-(--wire) px-8 py-6 text-center text-sm text-(--muted)">
            No Lead Agent is set up for this workspace yet.
          </p>
        )}

        {workers.length > 0 ? (
          <ul
            aria-label="Specialists"
            className="relative flex w-full flex-col gap-2 pl-6 sm:flex-row sm:flex-wrap sm:justify-center sm:gap-x-2 sm:gap-y-8 sm:pl-0"
          >
            {workers.map((w) => (
              <ViewTransition
                key={w.agent.id}
                enter="agent-in"
                exit="agent-out"
                update="agent-move"
                default="none"
              >
                <li data-testid={`agent-${w.agent.id}`} className="sm:w-46">
                  <Specialist worker={w} tasks={tasks} onOpen={() => show(w.agent.id)} />
                </li>
              </ViewTransition>
            ))}
          </ul>
        ) : (
          <p className="text-sm text-(--muted)">No specialists have joined this office yet.</p>
        )}
      </div>

      {read.state === "error" && !viewer ? (
        <p role="alert" className="mt-6 text-center text-sm text-(--wait)">
          What your agents are doing could not be read just now. {read.message}
        </p>
      ) : null}

      {retired.length > 0 ? (
        <details className="mt-8 text-sm text-(--muted)">
          <summary className="cursor-pointer">Retired agents ({retired.length})</summary>
          <ul className="mt-2 flex flex-wrap gap-4">
            {retired.map((a) => (
              <li key={a.id}>
                <Link href={`/app/${tenantId}/team/${a.id}`} className="underline">
                  {a.name}
                </Link>
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      <AgentPanel
        agent={agent}
        team={[...(lead ? [lead] : []), ...workers.map((w) => w.agent)]}
        open={open}
        onSelect={setSelected}
        onClose={() => setOpen(false)}
      />
    </>
  );
}

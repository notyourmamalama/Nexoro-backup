"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { agentStatus, agentWork, buildTeam, type TeamNode, type Work } from "@/lib/api/agents";
import { listTasks } from "@/lib/api/agents-api";
import type { Agent } from "@/lib/api/nexoro";

const TONE = {
  ok: "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300",
  busy: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300",
  off: "bg-neutral-200 text-neutral-700 dark:bg-neutral-800 dark:text-neutral-300",
};

export function StatusBadge({ agent, work }: { agent: Agent; work: Work }) {
  const s = agentStatus(agent, work);
  return <span className={`rounded-full px-2 py-0.5 text-xs ${TONE[s.tone]}`}>{s.label}</span>;
}

/** null: the tasks are not loaded yet or could not be read. */
type Loaded = Map<string, Work> | null;

function Card({ node, work, tenantId }: { node: TeamNode; work: Loaded; tenantId: string }) {
  const a = node.agent;
  return (
    <li data-testid={`agent-${a.id}`}>
      <Link
        href={`/app/${tenantId}/team/${a.id}`}
        className={`block rounded-md border p-3 text-sm hover:bg-neutral-50 dark:hover:bg-neutral-900 ${
          a.coordinator
            ? "border-2 border-neutral-900 dark:border-neutral-100"
            : "border-neutral-300 dark:border-neutral-700"
        }`}
      >
        <span className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{a.name}</span>
          {a.coordinator ? (
            <span className="rounded bg-neutral-900 px-1.5 py-0.5 text-xs text-white dark:bg-neutral-100 dark:text-neutral-900">
              Lead
            </span>
          ) : (
            <span className="rounded border border-neutral-400 px-1.5 py-0.5 text-xs">
              Specialist
            </span>
          )}
          <StatusBadge agent={a} work={work ? (work.get(a.id) ?? "idle") : "unknown"} />
        </span>
        {a.role ? <span className="block text-xs font-medium">{a.role}</span> : null}
        <span className="block text-xs text-neutral-600 dark:text-neutral-400">
          {a.description || "No description yet."}
        </span>
      </Link>
      {node.children.length > 0 ? (
        <div className="ml-4 border-l border-neutral-300 pl-3 dark:border-neutral-700">
          <p className="py-1 text-xs text-neutral-500">Delegates to</p>
          <ul className="flex flex-col gap-2">
            {node.children.map((c) => (
              <Card key={c.agent.id} node={c} work={work} tenantId={tenantId} />
            ))}
          </ul>
        </div>
      ) : null}
    </li>
  );
}

/** The AI team: the Lead first, its specialists beneath it, each one opening its profile. */
export function TeamPanel({ tenantId, agents }: { tenantId: string; agents: Agent[] }) {
  const [work, setWork] = useState<Loaded>(null);
  useEffect(() => {
    // shortcut: reads the newest 100 tasks; an older one still open would be missed
    listTasks(tenantId, { limit: 100 })
      .then((t) => setWork(agentWork(t)))
      .catch(() => setWork(null));
  }, [tenantId]);
  if (agents.length === 0) {
    return <p className="text-sm text-neutral-500">No agents are set up for this workspace yet.</p>;
  }
  return (
    <ul className="flex flex-col gap-2" aria-label="Your AI team">
      {buildTeam(agents).map((n) => (
        <Card key={n.agent.id} node={n} work={work} tenantId={tenantId} />
      ))}
    </ul>
  );
}

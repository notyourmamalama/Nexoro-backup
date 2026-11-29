"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { agentStatus, busyAgents, buildTeam, type TeamNode } from "@/lib/api/agents";
import { listTasks } from "@/lib/api/agents-api";
import type { Agent } from "@/lib/api/nexoro";

const TONE = {
  ok: "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300",
  busy: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300",
  off: "bg-neutral-200 text-neutral-700 dark:bg-neutral-800 dark:text-neutral-300",
};

export function StatusBadge({ agent, busy }: { agent: Agent; busy: boolean }) {
  const s = agentStatus(agent, busy);
  return <span className={`rounded-full px-2 py-0.5 text-xs ${TONE[s.tone]}`}>{s.label}</span>;
}

function Card({ node, busy, tenantId }: { node: TeamNode; busy: Set<string>; tenantId: string }) {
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
          <StatusBadge agent={a} busy={busy.has(a.id)} />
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
              <Card key={c.agent.id} node={c} busy={busy} tenantId={tenantId} />
            ))}
          </ul>
        </div>
      ) : null}
    </li>
  );
}

/** The AI team: the Lead first, its specialists beneath it, each one opening its profile. */
export function TeamPanel({ tenantId, agents }: { tenantId: string; agents: Agent[] }) {
  const [busy, setBusy] = useState<Set<string>>(new Set());
  useEffect(() => {
    // Best effort: without task access every agent simply shows Ready.
    listTasks(tenantId, { limit: 100 })
      .then((t) => setBusy(busyAgents(t)))
      .catch(() => undefined);
  }, [tenantId]);
  if (agents.length === 0) {
    return <p className="text-sm text-neutral-500">No agents are set up for this workspace yet.</p>;
  }
  return (
    <ul className="flex flex-col gap-2" aria-label="Your AI team">
      {buildTeam(agents).map((n) => (
        <Card key={n.agent.id} node={n} busy={busy} tenantId={tenantId} />
      ))}
    </ul>
  );
}

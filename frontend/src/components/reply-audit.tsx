"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { useOffice } from "@/components/office-provider";
import { getMe, listAgents } from "@/lib/api/nexoro";
import type { ReplyProposal } from "@/lib/api/reply-view";
import { auditRows, type AuditRow } from "@/lib/api/task-view";
import { listTaskApprovals, listTaskEvents } from "@/lib/api/tasks";

/** Who prepared this email, from which task, and the history of every decision about it (read from the task's own
 * audit events and approval records; nothing here is a second store). Shows a short note if the history cannot be read. */
export function ReplyAudit({
  tenantId,
  proposal,
  refreshKey,
}: {
  tenantId: string;
  proposal: ReplyProposal;
  refreshKey: string;
}) {
  const { names } = useOffice();
  const [rows, setRows] = useState<AuditRow[] | null>(null);
  const [agent, setAgent] = useState<string | null>(null);
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => {
    let off = false;
    const task = proposal.send_task_id;
    Promise.all([
      getMe(),
      listAgents(tenantId),
      task ? listTaskEvents(tenantId, task) : Promise.resolve([]),
      task ? listTaskApprovals(tenantId, task) : Promise.resolve([]),
    ])
      .then(([me, agents, events, approvals]) => {
        if (off) return;
        setAgent(agents.find((a) => a.id === proposal.agent_id)?.name ?? null);
        setRows(auditRows(proposal, events, approvals, me.user_id, names));
      })
      .catch(() => {
        if (!off) setUnavailable(true);
      });
    return () => {
      off = true;
    };
    // refreshKey changes when the proposal's state does (a decision, a send), so the history follows it
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tenantId, proposal.id, proposal.send_task_id, refreshKey, names]);

  return (
    <section
      aria-label="Audit history"
      className="rounded-lg border border-neutral-200 p-4 text-sm dark:border-neutral-800"
    >
      <h2 className="mb-1 font-medium">History</h2>
      <p className="text-neutral-600 dark:text-neutral-400">
        Prepared by {agent ?? "an agent"}
        {" · "}
        <Link href={`/app/${tenantId}/tasks/${proposal.origin_task_id}`} className="underline">
          the task behind this reply
        </Link>
      </p>
      {unavailable ? (
        <p className="mt-2 text-neutral-500">The detailed history could not be loaded.</p>
      ) : rows === null ? (
        <p className="mt-2 text-neutral-500">Loading…</p>
      ) : rows.length === 0 ? (
        <p className="mt-2 text-neutral-500">Nothing has happened yet.</p>
      ) : (
        <ol className="mt-2 flex flex-col gap-1">
          {rows.map((r, i) => (
            <li key={`${r.when}-${i}`} className="flex gap-3">
              <time className="w-44 shrink-0 text-neutral-500" dateTime={r.when}>
                {new Date(r.when).toLocaleString()}
              </time>
              <span>
                {r.what}
                {r.who ? ` — ${r.who}` : ""}
              </span>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

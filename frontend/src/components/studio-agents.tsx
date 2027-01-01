"use client";

import Link from "next/link";
import { useState } from "react";

import type { MonitoredAgent, TenantMonitor } from "../lib/api/studio";
import { AGENT_STATES, agentState, usageTotals, type AgentState } from "../lib/api/studio-view";
import { StudioConfigure } from "./studio-configure";
import { StopForm } from "./studio-emergency";
import { TaskTable } from "./studio-monitoring";
import { Coverage } from "./studio-picker";
import { useStudio } from "./studio-store";
import {
  count,
  DataTable,
  Dialog,
  Field,
  ClientName,
  Id,
  PageHeader,
  Panel,
  Pill,
  when,
  type Tone,
} from "./studio-ui";

const TONES: Record<AgentState, Tone> = {
  running: "live",
  active: "ok",
  idle: "idle",
  failed: "bad",
  suspended: "bad",
  disabled: "none",
  retired: "none",
};
const title = (state: string) => state[0].toUpperCase() + state.slice(1);

type AgentRow = {
  tenant: string;
  agent: MonitoredAgent;
  state: AgentState;
  tokens: number;
  tasks: TenantMonitor["recent"];
};

function agentRows(tenant: string, m: TenantMonitor): AgentRow[] {
  return m.agents.map((agent) => {
    const used = usageTotals(m.usage.filter((u) => u.agent_id === agent.id));
    return {
      tenant,
      agent,
      state: agentState(agent, m.recent),
      tokens: used.input + used.output,
      tasks: m.recent.filter((t) => t.agent_id === agent.id),
    };
  });
}

/** One agent: what staff may see of it, and every change staff may make. */
function AgentDialog({ row, onClose }: { row: AgentRow; onClose: () => void }) {
  const { read } = useStudio();
  const { agent, tenant } = row;
  const refresh = () => void read(tenant).catch(() => {}); // the action itself worked; the page keeps its last read
  const facts: [string, React.ReactNode][] = [
    ["Agent", <Id key="a" value={agent.id} />],
    ["Kind", agent.coordinator ? "Lead Agent" : "Specialist"],
    ["Workspace", <ClientName key="w" id={tenant} />],
    [
      "Status",
      <Pill key="s" tone={TONES[row.state]}>
        {title(row.state)}
      </Pill>,
    ],
    ["Meaning", AGENT_STATES[row.state]],
    ["Created", when(agent.created_at)],
    ["Tokens used", count(row.tokens)],
    ["Name, model, tools and permissions", "Not shared with staff by the server"],
  ];
  return (
    <Dialog title={agent.coordinator ? "Lead Agent" : "Specialist"} onClose={onClose}>
      <dl className="grid grid-cols-[auto_1fr] gap-x-5 gap-y-1.5">
        {facts.map(([name, value]) => (
          <div key={name} className="contents">
            <dt className="st-muted max-w-[150px]">{name}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {agent.lifecycle === "retired" ? (
        <p className="st-muted mt-4">A retired agent cannot be changed or brought back.</p>
      ) : (
        <>
          <details className="mt-4 border-t border-(--line) pt-3">
            <summary className="cursor-pointer font-medium">Publish a new version</summary>
            <div className="pt-3">
              <StudioConfigure tenant={tenant} agent={agent.id} onDone={refresh} />
            </div>
          </details>
          <details className="mt-3 border-t border-(--line) pt-3">
            <summary className="cursor-pointer font-medium">
              {agent.staff_stopped ? "Resume this agent" : "Stop this agent"}
            </summary>
            <div className="pt-3">
              <StopForm
                key={String(agent.staff_stopped)}
                scope="agent"
                tenant={tenant}
                agent={agent.id}
                only={agent.staff_stopped ? "resume" : "stop"}
                onDone={refresh}
              />
            </div>
          </details>
          <p className="mt-3 border-t border-(--line) pt-3">
            <Link href={`/studio/workspaces/${tenant}?tab=access`} className="st-text-link">
              Skills, mailboxes and connections
            </Link>
          </p>
        </>
      )}
    </Dialog>
  );
}

export function AgentTable({
  monitors,
  showWorkspace,
}: {
  monitors: Record<string, TenantMonitor>;
  showWorkspace?: boolean;
}) {
  const [state, setState] = useState("all");
  const [open, setOpen] = useState<string | null>(null);
  const all = Object.entries(monitors).flatMap(([tenant, m]) => agentRows(tenant, m));
  const rows = all.filter((r) => state === "all" || r.state === state);
  const chosen = all.find((r) => r.agent.id === open);
  return (
    <>
      <div className="border-b border-(--line) px-4 py-3">
        <div className="max-w-[260px]">
          <Field label="Status">
            <select className="st-input" value={state} onChange={(e) => setState(e.target.value)}>
              <option value="all">All ({all.length})</option>
              {(Object.keys(AGENT_STATES) as AgentState[]).map((s) => (
                <option key={s} value={s}>
                  {title(s)} ({all.filter((r) => r.state === s).length})
                </option>
              ))}
            </select>
          </Field>
        </div>
      </div>
      <DataTable
        caption="Agents"
        rows={rows}
        rowKey={(r) => r.agent.id}
        empty={all.length === 0 ? "No agents to show yet." : "No agent has this status."}
        columns={[
          { label: "Agent", cell: (r) => <Id value={r.agent.id} /> },
          { label: "Kind", cell: (r) => (r.agent.coordinator ? "Lead" : "Specialist") },
          ...(showWorkspace
            ? [{ label: "Workspace", cell: (r: AgentRow) => <ClientName id={r.tenant} /> }]
            : []),
          {
            label: "Status",
            cell: (r) => (
              <span title={AGENT_STATES[r.state]}>
                <Pill tone={TONES[r.state]}>{title(r.state)}</Pill>
              </span>
            ),
          },
          {
            label: "Tokens used",
            cell: (r) => <span className="st-num">{count(r.tokens)}</span>,
          },
          {
            label: "Newest task",
            cell: (r) =>
              r.tasks[0] ? (
                <span className="st-num">{when(r.tasks[0].created_at)}</span>
              ) : (
                <span className="st-muted">none recent</span>
              ),
          },
          {
            label: "Actions",
            end: true,
            cell: (r) => (
              <button
                type="button"
                className="st-btn"
                data-small
                onClick={() => setOpen(r.agent.id)}
              >
                Manage
              </button>
            ),
          },
        ]}
      />
      {chosen ? <AgentDialog row={chosen} onClose={() => setOpen(null)} /> : null}
    </>
  );
}

export function StudioAgents() {
  const { monitors } = useStudio();
  return (
    <>
      <PageHeader title="Agent management">
        Agents of the workspaces you have read. The server gives staff each agent&apos;s id, state
        and usage, and keeps its name, model, tools and permissions to the client.
      </PageHeader>
      <Coverage />
      <Panel title="Agents" note="Status comes from each workspace's newest 100 tasks." flush>
        <AgentTable monitors={monitors} showWorkspace />
      </Panel>
    </>
  );
}

export function StudioActivity() {
  const { monitors } = useStudio();
  const [status, setStatus] = useState("all");
  const all = Object.entries(monitors)
    .flatMap(([tenant, m]) => m.recent.map((t) => ({ ...t, tenant })))
    .sort((a, b) => b.created_at.localeCompare(a.created_at));
  const found = [...new Set(all.map((t) => t.status))].sort();
  return (
    <>
      <PageHeader title="Agent activity">
        The newest tasks of the workspaces you have read. Staff see states, codes and times, never
        what the client wrote.
      </PageHeader>
      <Coverage />
      <Panel
        title="Tasks"
        note="Up to 100 of the newest per workspace."
        flush
        actions={
          <select
            aria-label="Status"
            className="st-input"
            value={status}
            onChange={(e) => setStatus(e.target.value)}
          >
            <option value="all">All statuses</option>
            {found.map((s) => (
              <option key={s} value={s}>
                {s.replaceAll("_", " ")}
              </option>
            ))}
          </select>
        }
      >
        <TaskTable
          showWorkspace
          tasks={all.filter((t) => status === "all" || t.status === status)}
          empty={all.length === 0 ? "No tasks to show yet." : "No task has this status."}
        />
      </Panel>
    </>
  );
}

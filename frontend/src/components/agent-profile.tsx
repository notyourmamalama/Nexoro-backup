"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { StatusBadge } from "@/components/agent-team";
import { ExternalIdentity } from "@/components/external-identity";
import { SkillsPanel } from "@/components/skills-panel";
import { TurnProgress } from "@/components/turn-progress";
import {
  ACCESS_TEXT,
  PLACEHOLDERS,
  builtinCapabilities,
  agentWork,
  toActivity,
  type AssignedSkill,
  type Connection,
  type Connector,
  type TaskRow,
  type Tool,
  type ToolAccess,
} from "@/lib/api/agents";
import {
  listAgentSkills,
  listAgentTools,
  listConnections,
  listConnectors,
  listTasks,
  listTools,
} from "@/lib/api/agents-api";
import type { Agent } from "@/lib/api/nexoro";

/** One section's data: loading, loaded, or why it could not be loaded (the rest of the page still works). */
type Part<T> = { state: "loading" } | { state: "ok"; data: T } | { state: "error" };
const loading = { state: "loading" } as const;

function usePart<T>(load: () => Promise<T>, key: string): Part<T> {
  const [part, setPart] = useState<Part<T>>(loading);
  useEffect(() => {
    let live = true;
    load().then(
      (data) => live && setPart({ state: "ok", data }),
      () => live && setPart({ state: "error" }),
    );
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return part;
}

function Section({
  title,
  id,
  children,
}: {
  title: string;
  id: string;
  children: React.ReactNode;
}) {
  return (
    <section aria-labelledby={id} className="reveal flex flex-col gap-2">
      <h2 id={id} className="font-medium">
        {title}
      </h2>
      {children}
    </section>
  );
}

function Fallback<T>({
  part,
  children,
}: {
  part: Part<T>;
  children: (data: T) => React.ReactNode;
}) {
  if (part.state === "loading") return <p className="text-sm text-neutral-500">Loading…</p>;
  if (part.state === "error") {
    return <p className="text-sm text-amber-700">This could not be loaded right now.</p>;
  }
  return <>{children(part.data)}</>;
}

export function AgentProfile({
  tenantId,
  agent,
  agents,
  signedOut,
  canEdit = false,
  isOwner = false,
}: {
  tenantId: string;
  agent: Agent;
  agents: Agent[];
  signedOut: () => void;
  canEdit?: boolean;
  isOwner?: boolean;
}) {
  const key = `${tenantId}/${agent.id}`;
  const [rev, setRev] = useState(0); // bumped after a skill change: skills and tool availability reload
  const skills = usePart(() => listAgentSkills(tenantId, agent.id), `${key}/${rev}`);
  const access = usePart(() => listAgentTools(tenantId, agent.id), `${key}/${rev}`);
  const tools = usePart(() => listTools(tenantId), key);
  const connectors = usePart(() => listConnectors(tenantId), key);
  const connections = usePart(() => listConnections(tenantId), key);
  const tasks = usePart(() => listTasks(tenantId, { agent_id: agent.id, limit: 20 }), key);
  const work = tasks.state === "ok" ? (agentWork(tasks.data).get(agent.id) ?? "idle") : "unknown";
  const parent = agents.find((a) => a.id === agent.parent_agent_id);
  const lead = agents.find((a) => a.coordinator && a.id !== agent.id);

  return (
    <div className="flex flex-col gap-8">
      <header className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-2xl font-semibold tracking-tight">{agent.name}</h1>
          <span className="rounded border border-neutral-400 px-1.5 py-0.5 text-xs">
            {agent.coordinator ? "Lead Agent" : "Specialist"}
          </span>
          <StatusBadge agent={agent} work={work} />
        </div>
        {agent.role ? <p className="text-sm font-medium">{agent.role}</p> : null}
        <p className="text-sm text-neutral-600 dark:text-neutral-400">
          {agent.description || "No description yet."}
        </p>
        <p className="text-xs text-neutral-500">
          {agent.coordinator
            ? "Receives your requests and delegates parts of them to specialists."
            : `Works on tasks delegated by ${(parent ?? lead)?.name ?? "the Lead Agent"}.`}
        </p>
      </header>

      <Section title="Responsibilities" id="resp">
        {agent.instructions ? (
          <details>
            <summary className="cursor-pointer text-sm">Instructions this agent follows</summary>
            <p className="mt-2 whitespace-pre-wrap text-xs text-neutral-700 dark:text-neutral-300">
              {agent.instructions}
            </p>
          </details>
        ) : (
          <p className="text-sm text-neutral-500">No instructions recorded.</p>
        )}
      </Section>

      <Section title="Built-in capabilities (implemented)" id="builtin">
        <ul className="flex flex-col gap-1 text-sm">
          {builtinCapabilities(agent).map((c) => (
            <li key={c.id} data-capability={c.id}>
              <span className="font-medium">{c.label}</span>
              <span className="block text-xs text-neutral-600 dark:text-neutral-400">
                {c.detail}
              </span>
            </li>
          ))}
        </ul>
      </Section>

      <Section title="Skills" id="skills">
        <Fallback part={skills}>
          {(list: AssignedSkill[]) => (
            <SkillsPanel
              tenantId={tenantId}
              agentId={agent.id}
              assigned={list}
              tools={tools.state === "ok" ? tools.data : []}
              canEdit={canEdit}
              onChanged={() => setRev((n) => n + 1)}
            />
          )}
        </Fallback>
      </Section>

      <Section title="External identity" id="identity">
        <ExternalIdentity tenantId={tenantId} agent={agent} isOwner={isOwner} canRead={canEdit} />
      </Section>

      <Permissions
        access={access}
        tools={tools}
        connectors={connectors}
        connections={connections}
      />

      <Section title="Not available yet" id="placeholders">
        <ul className="flex flex-col gap-1 text-sm" data-testid="placeholders">
          {PLACEHOLDERS.map((p) => (
            <li key={p.id} className="text-neutral-600 dark:text-neutral-400">
              <span className="font-medium">{p.label}</span>
              <span className="block text-xs">{p.detail}</span>
            </li>
          ))}
        </ul>
      </Section>

      <Section title="Recent activity" id="activity">
        <Fallback part={tasks}>
          {(list: TaskRow[]) => (
            <Activity tenantId={tenantId} list={list} agents={agents} signedOut={signedOut} />
          )}
        </Fallback>
      </Section>
    </div>
  );
}

function Permissions({
  access,
  tools,
  connectors,
  connections,
}: {
  access: Part<ToolAccess[]>;
  tools: Part<Tool[]>;
  connectors: Part<Connector[]>;
  connections: Part<Connection[]>;
}) {
  return (
    <Section title="Permissions and connected accounts" id="perms">
      <p className="rounded-md bg-neutral-100 p-2 text-xs text-neutral-700 dark:bg-neutral-900 dark:text-neutral-300">
        This page only shows permissions; it cannot change them. For tools that need a connected
        account, the platform checks the skill, the connection and the grant before a call, but
        requests typed in the chat are given no tools, so no connected-account tool runs from chat
        today. Credentials are never shown.
      </p>
      <Fallback part={access}>
        {(list: ToolAccess[]) => (
          <div>
            <h3 className="text-sm font-medium">Tools this agent&apos;s skills need</h3>
            {list.length === 0 ? (
              <p className="text-sm text-neutral-500">
                None. No skill of this agent requires a connected-account tool.
              </p>
            ) : (
              <ul className="flex flex-col gap-1 text-sm" data-testid="tool-access">
                {list.map((a) => {
                  const tool =
                    tools.state === "ok" ? tools.data.find((t) => t.id === a.tool_id) : null;
                  return (
                    <li key={`${a.skill_id}-${a.tool_id}`} data-available={a.available}>
                      <span className="font-medium">{tool?.name ?? a.tool_id}</span>
                      {tool ? (
                        <span className="ml-2 text-xs text-neutral-500">risk: {tool.risk}</span>
                      ) : null}
                      <span
                        className={`block text-xs ${a.available ? "text-emerald-700" : "text-amber-700"}`}
                      >
                        {ACCESS_TEXT[a.reason]}
                      </span>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        )}
      </Fallback>
      <Fallback part={connectors}>
        {(catalog: Connector[]) => (
          <div>
            <h3 className="text-sm font-medium">Accounts</h3>
            <ul className="flex flex-col gap-1 text-sm" data-testid="connectors">
              {catalog.map((c) => {
                const mine =
                  connections.state === "ok"
                    ? connections.data.filter((x) => x.connector_id === c.id)
                    : [];
                const usable = new Set(
                  access.state === "ok" ? access.data.flatMap((a) => a.connection_ids) : [],
                );
                return (
                  <li key={c.id}>
                    <span className="font-medium">{c.name}</span>
                    <span className="block text-xs text-neutral-600 dark:text-neutral-400">
                      {!c.configured
                        ? "Cannot be connected yet: not set up on this platform."
                        : mine.length === 0
                          ? "Not connected."
                          : null}
                    </span>
                    {mine.map((m) => (
                      <span key={m.id} className="block text-xs">
                        {m.label}: {m.status}
                        {m.status === "active"
                          ? usable.has(m.id)
                            ? " · shared with this agent"
                            : " · not shared with this agent"
                          : ""}
                      </span>
                    ))}
                  </li>
                );
              })}
            </ul>
          </div>
        )}
      </Fallback>
    </Section>
  );
}

function Activity({
  tenantId,
  list,
  agents,
  signedOut,
}: {
  tenantId: string;
  list: TaskRow[];
  agents: Agent[];
  signedOut: () => void;
}) {
  const [open, setOpen] = useState<string | null>(null);
  const name = (id: string | null) => agents.find((a) => a.id === id)?.name ?? "another agent";
  const rows = toActivity(list);
  if (rows.length === 0) return <p className="text-sm text-neutral-500">No work yet.</p>;
  return (
    <ul className="flex flex-col gap-2 text-sm" data-testid="activity">
      {rows.map((t) => (
        <li key={t.id} className="rounded-md border border-neutral-300 p-2 dark:border-neutral-700">
          <p className="font-medium">{t.title}</p>
          <p className="text-xs text-neutral-600 dark:text-neutral-400">
            {t.status}
            {t.kind === "delegated" ? ` · delegated by ${name(t.delegated_by_agent_id)}` : ""}
            {t.error_code ? ` · ${t.error_code}` : ""} · {new Date(t.created_at).toLocaleString()}
          </p>
          <div className="mt-1 flex gap-3 text-xs">
            <button
              type="button"
              className="underline"
              aria-expanded={open === t.id}
              onClick={() => setOpen(open === t.id ? null : t.id)}
            >
              {open === t.id ? "Hide progress" : "Show progress"}
            </button>
            {t.conversation_id ? (
              <Link className="underline" href={`/app/${tenantId}/chat/${t.conversation_id}`}>
                Open conversation
              </Link>
            ) : null}
          </div>
          {open === t.id ? (
            <div className="mt-2">
              <TurnProgress tenantId={tenantId} taskId={t.root} onSignedOut={signedOut} />
            </div>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

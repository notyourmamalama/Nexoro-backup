/** What Master Studio works out from the server's answers. Pure, so every rule here has a test. */

import { ApiError } from "./client";
import { isId, type MonitoredAgent, type MonitoredTask, type TenantMonitor } from "./studio";

/** A failure in the server's own words when it wrote a sentence. A half-finished creation names the id to retry with,
 * and hiding that would lead staff to create the client twice. Fixed codes stay behind the general message. */
export function serverSaid(error: unknown): string | null {
  if (!(error instanceof ApiError)) return null;
  if (error.code?.endsWith(".")) return error.code;
  return error.status === 422
    ? "The server refused these details. Check the ids and values, then try again."
    : null;
}

/** The server has no such address yet: 405 when only creating is possible there. Any other failure is a real one. */
export const notOffered = (error: unknown): boolean =>
  error instanceof ApiError && (error.status === 404 || error.status === 405);

export type AgentState =
  "running" | "active" | "idle" | "failed" | "suspended" | "disabled" | "retired";

export const AGENT_STATES: Record<AgentState, string> = {
  running: "Working on a task now",
  active: "Has work queued, retrying or waiting for approval",
  idle: "Nothing in progress",
  failed: "Its newest task failed",
  suspended: "Stopped by Nexoro staff",
  disabled: "Turned off in the workspace",
  retired: "Retired for good",
};

const WAITING = ["pending", "queued", "retrying", "awaiting_approval", "paused"];

/** One agent's state from its flags and the newest tasks (newest first). A stop always wins over its tasks. */
export function agentState(agent: MonitoredAgent, recent: MonitoredTask[]): AgentState {
  if (agent.lifecycle === "retired") return "retired";
  if (agent.staff_stopped) return "suspended";
  if (!agent.enabled) return "disabled";
  const own = recent.filter((t) => t.agent_id === agent.id);
  if (own.some((t) => t.status === "running")) return "running";
  if (own.some((t) => WAITING.includes(t.status))) return "active";
  return own[0]?.status === "failed" ? "failed" : "idle";
}

export type Totals = {
  agents: number;
  running: number;
  approvals: number;
  failed: number;
  input: number;
  output: number;
  runs: number;
  tools: number;
};

export function usageTotals(rows: TenantMonitor["usage"]) {
  const sum = (category: string) =>
    rows.filter((r) => r.category === category).reduce((n, r) => n + Number(r.quantity), 0);
  return {
    input: sum("model_input_tokens"),
    output: sum("model_output_tokens"),
    runs: sum("task_execution"),
    tools: sum("tool_execution"),
  };
}

/** Totals over the workspaces that were read, which is never the whole platform. Retired agents are not counted. */
export function totals(monitors: TenantMonitor[]): Totals {
  const out: Totals = {
    agents: 0,
    running: 0,
    approvals: 0,
    failed: 0,
    input: 0,
    output: 0,
    runs: 0,
    tools: 0,
  };
  for (const m of monitors) {
    const used = usageTotals(m.usage);
    out.agents += m.agents.filter((a) => a.lifecycle !== "retired").length;
    out.running += m.queue.running ?? 0;
    out.approvals += m.queue.awaiting_approval ?? 0;
    out.failed += m.queue.failed ?? 0;
    out.input += used.input;
    out.output += used.output;
    out.runs += used.runs;
    out.tools += used.tools;
  }
  return out;
}

/** A read of an unknown id answers with empty lists, not "not found"; every real client has a Lead from the start. */
export const looksUnknown = (m: TenantMonitor): boolean =>
  m.agents.length === 0 && Object.keys(m.queue).length === 0;

/** A workspace this staff member opened or created in this browser. */
export type Saved = {
  id: string;
  /** when it was created here; null when it was only opened */
  createdAt: number | null;
  addedAt: number;
  /** the last status set from this browser; the server cannot be asked for the current one */
  status: "active" | "suspended" | null;
  statusAt: number | null;
};

const number = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;

/** The stored list, keeping only entries that are well formed. */
export function parseSaved(raw: string | null): Saved[] {
  let list: unknown;
  try {
    list = JSON.parse(raw ?? "[]");
  } catch {
    return [];
  }
  if (!Array.isArray(list)) return [];
  return (list as (Partial<Saved> | null)[]).flatMap((s) =>
    s && typeof s.id === "string" && isId(s.id)
      ? [
          {
            id: s.id,
            createdAt: number(s.createdAt),
            addedAt: number(s.addedAt) ?? 0,
            status: s.status === "active" || s.status === "suspended" ? s.status : null,
            statusAt: number(s.statusAt),
          },
        ]
      : [],
  );
}

/** Adds the workspace, or changes only the given fields of the one already there. */
export function remember(list: Saved[], id: string, now: number, change: Partial<Saved> = {}) {
  const known = list.find((s) => s.id === id);
  if (known) return list.map((s) => (s.id === id ? { ...s, ...change } : s));
  return [{ id, createdAt: null, addedAt: now, status: null, statusAt: null, ...change }, ...list];
}

export type Row = { saved: Saved; agents: number | null; tokens: number | null };
export type Sort = "added" | "agents" | "tokens" | "created";

/** The table's rows: searched, filtered and sorted, largest or newest first; what is unknown goes last. */
export function workspaceRows(
  list: Saved[],
  monitors: Record<string, TenantMonitor | undefined>,
  names: Record<string, string | null>,
  query: string,
  status: string,
  sort: Sort,
): Row[] {
  const text = query.trim().toLowerCase();
  const key = (r: Row) =>
    sort === "agents"
      ? r.agents
      : sort === "tokens"
        ? r.tokens
        : sort === "created"
          ? r.saved.createdAt
          : r.saved.addedAt;
  return list
    .filter((s) => s.id.includes(text) || names[s.id]?.toLowerCase().includes(text))
    .filter((s) => status === "all" || (s.status ?? "unknown") === status)
    .map((saved) => {
      const m = monitors[saved.id];
      const sums = m ? totals([m]) : null;
      return {
        saved,
        agents: sums ? sums.agents : null,
        tokens: sums ? sums.input + sums.output : null,
      };
    })
    .sort((a, b) => (key(b) ?? -1) - (key(a) ?? -1));
}

export type Platform = {
  checkedAt: number | null;
  /** null: could not be asked */
  api: boolean | null;
  version: string | null;
  checks: Record<string, boolean> | null;
  stopped: boolean | null;
};

export type Overall = "checking" | "stopped" | "down" | "degraded" | "unknown" | "healthy";

/** One word for the platform. Healthy needs every answer to be good: a missing answer is never healthy. */
export function overall(p: Platform): Overall {
  if (p.checkedAt === null) return "checking";
  if (!p.api) return "down";
  if (p.stopped) return "stopped";
  if (p.checks && Object.values(p.checks).includes(false)) return "degraded";
  if (p.checks === null || Object.keys(p.checks).length === 0 || p.stopped === null)
    return "unknown";
  return "healthy";
}

export type Alert = { key: string; tone: "bad" | "warn"; text: string; tenant: string | null };

/** What needs a person, worst first: the platform, then each workspace that was read. */
export function alerts(
  platform: Platform,
  monitors: Record<string, TenantMonitor | undefined>,
): Alert[] {
  const out: Alert[] = [];
  const add = (key: string, tone: Alert["tone"], text: string, tenant: string | null = null) =>
    out.push({ key, tone, text, tenant });
  if (platform.stopped) add("stopped", "bad", "All execution is stopped by Nexoro staff.");
  if (platform.checkedAt !== null && !platform.api) add("api", "bad", "The API did not answer.");
  for (const [name, ok] of Object.entries(platform.checks ?? {}))
    if (!ok) add(`check-${name}`, "bad", `The ${name.replaceAll("_", " ")} check is failing.`);
  for (const [id, m] of Object.entries(monitors)) {
    if (!m) continue;
    const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
    const budget = m.errors.token_budget_exhausted ?? 0;
    if (budget > 0)
      add(`${id}-budget`, "bad", `${count(budget, "task", "tasks")} ran out of token budget.`, id);
    const failed = (m.queue.failed ?? 0) - budget;
    if (failed > 0) add(`${id}-failed`, "bad", `${count(failed, "task", "tasks")} failed.`, id);
    const stopped = m.agents.filter((a) => a.staff_stopped && a.lifecycle !== "retired").length;
    if (stopped > 0)
      add(`${id}-stopped`, "warn", `${count(stopped, "agent is", "agents are")} stopped.`, id);
    const waiting = m.queue.awaiting_approval ?? 0;
    if (waiting > 0)
      add(
        `${id}-approval`,
        "warn",
        `${count(waiting, "task waits", "tasks wait")} for the client's approval.`,
        id,
      );
  }
  return out.sort((a, b) => Number(b.tone === "bad") - Number(a.tone === "bad"));
}

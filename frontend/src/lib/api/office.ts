/** The office picture: who sits under the Lead, what each agent is doing, the lines between them and the activity
 * trail. All worked out from the workspace's own agents and tasks. Pure, so it is easy to test. */

import {
  agentStatus,
  agentWork,
  buildTeam,
  isActiveTask,
  type AgentStatus,
  type TeamNode,
} from "./agents";
import type { Agent, TaskStatus, Conversation } from "./nexoro";
import { isActive, isCustomerTask, lastChange, plainTitle } from "./task-view";
import type { Task } from "./tasks";

// ----------------------------------------------------------------------------- who

export type Worker = {
  agent: Agent;
  /** the specialist it reports to, when that is not the Lead */
  manager: string | null;
  /** false: it is on no Lead's team, so no line is drawn */
  linked: boolean;
};

export function workforce(agents: Agent[]): {
  lead: Agent | null;
  workers: Worker[];
  retired: Agent[];
} {
  const roots = buildTeam(agents.filter((a) => a.lifecycle !== "retired"));
  const lead =
    roots.find((n) => n.agent.coordinator && n.agent.enabled) ??
    roots.find((n) => n.agent.coordinator);
  const workers: Worker[] = [];
  const walk = (node: TeamNode, manager: string | null, linked: boolean) => {
    workers.push({ agent: node.agent, manager, linked });
    node.children.forEach((c) => walk(c, node.agent.name, linked));
  };
  lead?.children.forEach((n) => walk(n, null, true));
  roots.filter((n) => n !== lead).forEach((n) => walk(n, null, false));
  return {
    lead: lead?.agent ?? null,
    workers,
    retired: agents.filter((a) => a.lifecycle === "retired"),
  };
}

const MASCOTS = 8; // public/agents/fox-1.webp to fox-8.webp

/** Which mascot is a specialist's face. `agents` comes oldest first with the retired ones kept, so a face never
 * changes and the first eight differ. */
export const mascot = (agents: Agent[], id: string): number =>
  (Math.max(
    0,
    agents.filter((a) => !a.coordinator).findIndex((a) => a.id === id),
  ) %
    MASCOTS) +
  1;

// ----------------------------------------------------------------------------- doing what

const URGENCY: TaskStatus[] = [
  "running",
  "retrying",
  "paused",
  "awaiting_approval",
  "queued",
  "pending",
];

/** The one unfinished task to show for an agent. */
export function currentTask(tasks: Task[], agentId: string): Task | null {
  return (
    tasks
      .filter((t) => t.agent_id === agentId && isActive(t.status))
      .sort((a, b) => URGENCY.indexOf(a.status) - URGENCY.indexOf(b.status))[0] ?? null
  );
}

/** It works on a desktop right now, or a person paused it there, so its screen can be watched. While it waits for an
 * approval, the approval shows the screen. */
export const onDesktop = (t: Task): boolean =>
  (t.status === "running" || t.status === "paused") &&
  (t.tool_scope ?? []).some((tool) => tool.startsWith("computer."));

/** The person's newest chat with this agent. One about a customer is not theirs to continue here.
 * shortcut: the server lists the newest conversations only; an older chat starts anew until it can filter by agent. */
export const ownChat = (all: Conversation[], agentId: string): Conversation | null =>
  all.find((c) => c.agent_id === agentId && !c.subject_ref) ?? null;

/** The agent `step` places further in the office, round and round; null when there is no other. */
export function neighbour(team: Agent[], id: string, step: 1 | -1): Agent | null {
  const at = team.findIndex((a) => a.id === id);
  return at < 0 || team.length < 2 ? null : team[(at + step + team.length) % team.length];
}

const handedOver = (tasks: Task[]) =>
  tasks.filter((t) => t.origin === "delegation" && t.agent_id && isActiveTask(t.status));

/** The agents doing delegated work right now. */
export const delegatedTo = (tasks: Task[]): Set<string> =>
  new Set(handedOver(tasks).map((t) => t.agent_id as string));

/** `live`: something is happening now, so the indicator may move. */
export type OfficeStatus = AgentStatus & { live: boolean };

/** `tasks` null: not loaded, or could not be read. The Lead's own task completes as soon as it has delegated, so its
 * specialists' unfinished work is what says it is still busy. */
export function officeStatus(agent: Agent, tasks: Task[] | null): OfficeStatus {
  const work = tasks ? (agentWork(tasks).get(agent.id) ?? "idle") : "unknown";
  const on = agent.enabled && agent.lifecycle !== "retired";
  if (
    on &&
    work === "idle" &&
    handedOver(tasks ?? []).some((t) => t.delegated_by_agent_id === agent.id)
  )
    return { label: "Coordinating", tone: "busy", live: true };
  return { ...agentStatus(agent, work), live: on && work === "working" };
}

// ----------------------------------------------------------------------------- what happened

export type ActivityRow = {
  key: string;
  at: string;
  who: string;
  what: string;
  title: string;
  taskId: string;
};

const OUTCOME: Partial<Record<TaskStatus, string>> = {
  completed: "finished",
  failed: "could not finish",
  cancelled: "was cancelled",
  awaiting_approval: "is waiting for your approval",
  paused: "is paused",
};

export function activity(tasks: Task[], agents: Agent[]): ActivityRow[] {
  const names = new Map(agents.map((a) => [a.id, a.name]));
  const name = (id: string | null | undefined) => (id && names.get(id)) || "An agent";
  const rows: ActivityRow[] = [];
  for (const t of tasks) {
    const row = (part: string, at: string, who: string, what: string) =>
      rows.push({
        key: `${t.id}:${part}`,
        at,
        who,
        what,
        title: plainTitle(t.title),
        taskId: t.id,
      });
    if (t.origin === "delegation")
      row(
        "start",
        t.created_at,
        name(t.delegated_by_agent_id),
        `handed work to ${name(t.agent_id)}`,
      );
    else if (isCustomerTask(t)) row("start", t.created_at, "Your office", "received a request");
    const outcome = OUTCOME[t.status];
    if (outcome) row("end", lastChange(t), name(t.agent_id), outcome);
  }
  return rows.sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
}

// ----------------------------------------------------------------------------- the lines

/** Where a specialist's avatar is, in the drawing's own pixels. */
export type Anchor = { id: string; x: number; top: number; left: number; mid: number };
type Point = [x: number, y: number];

const RAIL = 28; // how far above a row its horizontal line runs
const SIDE = 14; // how far left of a single column its vertical line runs
const CORNER = 12;

/** Straight segments with rounded corners. */
function path(points: Point[]): string {
  const p = points.filter(
    (q, i) => i === 0 || q[0] !== points[i - 1][0] || q[1] !== points[i - 1][1],
  );
  const gap = (a: Point, b: Point) => Math.hypot(a[0] - b[0], a[1] - b[1]);
  const toward = (a: Point, b: Point, r: number) =>
    `${a[0] + ((b[0] - a[0]) * r) / gap(a, b)} ${a[1] + ((b[1] - a[1]) * r) / gap(a, b)}`;
  return p
    .map((q, i) => {
      if (i === 0) return `M${q[0]} ${q[1]}`;
      if (i === p.length - 1) return `L${q[0]} ${q[1]}`;
      const r = Math.min(CORNER, gap(p[i - 1], q) / 2, gap(p[i + 1], q) / 2);
      return `L${toward(q, p[i - 1], r)} Q${q[0]} ${q[1]} ${toward(q, p[i + 1], r)}`;
    })
    .join(" ");
}

/** One line from the Lead to each specialist, for any number of them in any number of rows. A lower row is reached
 * through the gaps between the specialists above it; a single column (a phone) along its left side. */
export function connectors(
  lead: { x: number; bottom: number },
  anchors: Anchor[],
): Record<string, string> {
  const rows: Anchor[][] = [];
  for (const a of [...anchors].sort((p, q) => p.top - q.top || p.x - q.x)) {
    const row = rows.at(-1);
    if (row && Math.abs(row[0].top - a.top) < 4) row.push(a);
    else rows.push([a]);
  }
  const lines: Record<string, string> = {};
  if (rows.length > 1 && rows.every((r) => r.length === 1)) {
    for (const [a] of rows) {
      const x = a.left - SIDE;
      lines[a.id] = path([
        [x, lead.bottom],
        [x, a.mid],
        [a.left, a.mid],
      ]);
    }
    return lines;
  }
  const trunk: Point[] = [[lead.x, lead.bottom]];
  for (const row of rows) {
    const rail = row[0].top - RAIL;
    trunk.push([trunk[trunk.length - 1][0], rail]);
    for (const a of row) lines[a.id] = path([...trunk, [a.x, rail], [a.x, a.top]]);
    const gaps = row.slice(1).map((a, i) => (a.x + row[i].x) / 2);
    gaps.sort((p, q) => Math.abs(p - lead.x) - Math.abs(q - lead.x));
    trunk.push([gaps[0] ?? lead.x, rail]);
  }
  return lines;
}

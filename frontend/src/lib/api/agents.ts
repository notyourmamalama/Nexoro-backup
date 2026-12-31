/** Read-only calls and pure helpers for the Agent Workspace: team, profile, permissions, activity.
 *  Everything here DISPLAYS what the backend reports; nothing changes a permission or a connection. */

import type { Agent, TaskStatus } from "@/lib/api/nexoro";

export type AssignedSkill = {
  skill_id: string;
  skill_name: string;
  version: number;
  skill: { instructions?: string; required_tools: { name: string }[] };
};
export type AccessReason =
  | "ok"
  | "tool_not_registered"
  | "tool_disabled"
  | "no_connection"
  | "insufficient_scopes"
  | "connection_not_granted";
export type ToolAccess = {
  tool_id: string;
  skill_id: string;
  skill_version: number;
  available: boolean;
  reason: AccessReason;
  connection_ids: string[];
};
export type Tool = {
  id: string;
  name: string;
  description: string;
  connector_id: string;
  risk: "read" | "write" | "sensitive";
  enabled: boolean;
};
export type Connector = {
  id: string;
  name: string;
  description: string;
  configured: boolean;
};
export type Connection = {
  id: string;
  connector_id: string;
  label: string;
  status: "active" | "revoked" | "expired";
  scopes: string[];
};
export type TaskRow = {
  id: string;
  title: string;
  status: TaskStatus;
  agent_id: string | null;
  parent_task_id: string | null;
  delegated_by_agent_id: string | null;
  conversation_id: string | null;
  depth: number;
  error_code: string | null;
  created_at: string;
  completed_at: string | null;
};

// ----------------------------------------------------------------------------- team

export type TeamNode = { agent: Agent; children: TeamNode[] };

/** The team as a tree. A specialist hangs under its recorded parent; one with none reports to the Lead
 *  (the Lead is the only agent that delegates). Retired agents are kept so history still resolves. */
export function buildTeam(agents: Agent[]): TeamNode[] {
  const byId = new Map(agents.map((a) => [a.id, a]));
  const lead = agents.find((a) => a.coordinator && a.enabled) ?? agents.find((a) => a.coordinator);
  const nodes = new Map<string, TeamNode>(agents.map((a) => [a.id, { agent: a, children: [] }]));
  const roots: TeamNode[] = [];
  for (const a of agents) {
    const node = nodes.get(a.id)!;
    const parent =
      a.parent_agent_id && a.parent_agent_id !== a.id && byId.has(a.parent_agent_id)
        ? a.parent_agent_id
        : !a.coordinator && lead && lead.id !== a.id
          ? lead.id
          : null;
    if (parent) nodes.get(parent)!.children.push(node);
    else roots.push(node);
  }
  const rank = (n: TeamNode) => (n.agent.coordinator ? 0 : 1);
  const order = (list: TeamNode[]) => {
    list.sort((x, y) => rank(x) - rank(y) || x.agent.name.localeCompare(y.agent.name));
    list.forEach((n) => order(n.children));
  };
  order(roots);
  return roots;
}

export type AgentStatus = { label: string; tone: "ok" | "busy" | "off" };

const ACTIVE: TaskStatus[] = ["pending", "queued", "running", "retrying"];
export const isActiveTask = (s: TaskStatus) => ACTIVE.includes(s);

/** What an agent's tasks say it is doing. `unknown`: they are not loaded, or could not be read. */
export type Work = "working" | "waiting" | "paused" | "idle" | "unknown";

const WORK: Record<Work, AgentStatus> = {
  working: { label: "Working", tone: "busy" },
  waiting: { label: "Waiting for approval", tone: "busy" },
  paused: { label: "Paused", tone: "busy" },
  idle: { label: "Ready", tone: "ok" },
  unknown: { label: "Status unavailable", tone: "off" },
};

/** Status from what the platform knows: retired or disabled, else what its tasks say. Never guessed. */
export function agentStatus(agent: Agent, work: Work): AgentStatus {
  if (agent.lifecycle === "retired") return { label: "Retired", tone: "off" };
  if (!agent.enabled) return { label: "Disabled", tone: "off" };
  return WORK[work];
}

/** Per agent, from the tasks loaded; running work outranks a wait. An agent not listed is idle. */
export function agentWork(tasks: Pick<TaskRow, "agent_id" | "status">[]): Map<string, Work> {
  const work = new Map<string, Work>();
  for (const t of tasks) {
    if (!t.agent_id) continue;
    if (isActiveTask(t.status)) work.set(t.agent_id, "working");
    else if (t.status === "awaiting_approval" && !work.has(t.agent_id))
      work.set(t.agent_id, "waiting");
    else if (t.status === "paused" && !work.has(t.agent_id)) work.set(t.agent_id, "paused");
  }
  return work;
}

// ----------------------------------------------------------------------------- capabilities

export type Capability = { id: string; label: string; detail: string };

/** What the platform's own code gives an agent, by its role in the team. These are IMPLEMENTED and fixed in
 *  code (app/execution): they are not stored per agent and cannot be switched on from here. */
export function builtinCapabilities(agent: Agent): Capability[] {
  const common: Capability[] = [
    {
      id: "converse",
      label: "Answer in a conversation",
      detail: "Replies to the customer using the workspace's language model.",
    },
  ];
  if (agent.coordinator) {
    return [
      ...common,
      {
        id: "delegate_task",
        label: "Delegate work to specialists",
        detail:
          "Hands a task to a specialist, follows its progress, and consolidates the results into one answer.",
      },
      {
        id: "create_report",
        label: "Create a PDF report",
        detail:
          "Writes a report from verified findings and attaches it to the reply. Cites only pages that exist.",
      },
      {
        id: "read_documents",
        label: "Read attached documents",
        detail: "Reads uploaded PDF and text files, and says when a document was only partly read.",
      },
    ];
  }
  return [
    ...common,
    {
      id: "delegated_work",
      label: "Work on tasks the Lead delegates",
      detail: "Receives a task from the Lead and returns a result for it to consolidate.",
    },
    {
      id: "document_findings",
      label: "Report document findings with evidence",
      detail:
        "When given a document, returns findings with page and quote; the platform checks each quote against the page.",
    },
  ];
}

/** Not built yet: shown so nobody assumes they exist. */
export const PLACEHOLDERS: Capability[] = [
  {
    id: "connect_account",
    label: "Connecting an account from this page",
    detail: "Use the Integrations page; this list only reports status.",
  },
  {
    id: "edit_permissions",
    label: "Changing an agent's permissions",
    detail: "Permissions are displayed here and cannot be edited from the workspace yet.",
  },
  {
    id: "desktop",
    label: "A permanent desktop or live screen for the agent",
    detail: "Not available.",
  },
];

export const ACCESS_TEXT: Record<AccessReason, string> = {
  ok: "Available: a connected account is granted to this agent.",
  tool_not_registered: "Not available: this tool is not installed on the platform.",
  tool_disabled: "Not available: this tool is switched off.",
  no_connection: "Not connected: no account is connected for this tool yet.",
  insufficient_scopes: "Not available: the connected account does not allow what this tool needs.",
  connection_not_granted: "Not granted: an account is connected but not shared with this agent.",
};

export type Activity = TaskRow & {
  kind: "delegated" | "own";
  /** The task whose progress to follow: a child task is shown inside its root. */
  root: string;
};

/** Newest first; a task another agent handed over is "delegated", the rest are the agent's own. */
export function toActivity(tasks: TaskRow[]): Activity[] {
  return [...tasks]
    .sort((a, b) => b.created_at.localeCompare(a.created_at))
    .map((t) => ({
      ...t,
      kind: t.parent_task_id ? "delegated" : "own",
      root: t.parent_task_id ?? t.id,
    }));
}

// ----------------------------------------------------------------------------- skills

export type Skill = {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  latest_version: number;
};

/** Skills the owner may still assign: enabled and not already on this agent. */
export const assignable = (all: Skill[], assigned: AssignedSkill[]): Skill[] =>
  all.filter((s) => s.enabled && !assigned.some((a) => a.skill_id === s.id));

/** Only owners and members may change assignments (the backend enforces it; this hides the buttons). */
export const canManage = (role: string | undefined): boolean =>
  role === "owner" || role === "member";

// A skill made from the workspace takes free text in and gives free text back; richer contracts come later.
const text = (field: string) => ({
  type: "object",
  properties: { [field]: { type: "string" } },
  required: [field],
});

export type NewSkill = { name: string; description: string; instructions: string; tools: string[] };

export const skillBody = (s: NewSkill) => ({
  name: s.name.trim(),
  description: s.description.trim(),
  instructions: s.instructions.trim(),
  required_tools: s.tools.map((name) => ({ name })),
  input_schema: text("request"),
  output_schema: text("result"),
});

export const skillError = (s: NewSkill): string | null =>
  !s.name.trim()
    ? "Give the skill a name."
    : !s.instructions.trim()
      ? "Say what the skill does."
      : null;

// ----------------------------------------------------------------------------- external identity

export const IDENTITY_CONNECTOR = "agentidentity";

export type ChannelAccess = {
  channel_id: string;
  kind: string;
  address: string;
  shared: boolean;
  status: "active" | "deactivated";
  can_send: boolean;
};
export type ExecutionSummary = {
  id: string;
  tool_id: string;
  status: string;
  error_code: string | null;
  task_id: string | null;
  created_at: string;
};
export type AgentIdentity = { channels: ChannelAccess[]; recent_executions: ExecutionSummary[] };
export type InboundEvent = {
  id: string;
  sender: string;
  subject: string;
  status: string;
  received_at: string;
};

export type IdentityState = "not_connected" | "not_provisioned" | "active" | "disconnected";

/** What the platform records: no key, no mailbox, a live mailbox, or one that lost its connection or was
 *  deactivated. (A suspension at the provider is not visible: its status values are not documented.) */
export function identityState(
  connection: Connection | undefined,
  channel: ChannelAccess | undefined,
): IdentityState {
  if (channel) {
    return channel.status === "active" && connection?.status === "active"
      ? "active"
      : "disconnected";
  }
  return connection?.status === "active" ? "not_provisioned" : "not_connected";
}

export const STATE_TEXT: Record<IdentityState, string> = {
  not_connected: "Not connected: no Agent Identity account key is stored for this workspace.",
  not_provisioned: "Connected, but this agent has no mailbox yet.",
  active: "Active: this agent has its own mailbox.",
  disconnected: "Disconnected: the mailbox or its account connection is no longer active.",
};

/** The mailbox name is the agent's own name as a handle. The provider keeps every name for good and the backend
 *  allows exactly one per environment, so the owner sees the name before creating it. */
const HANDLE = /^[a-z0-9]+(-[a-z0-9]+)*$/;
export const handleError = (h: string): string | null =>
  HANDLE.test(h) && h.length <= 63
    ? null
    : "Use lowercase letters, digits and single hyphens (up to 63 characters).";
export const suggestHandle = (name: string): string =>
  name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 63);

export const providerActivity = (list: ExecutionSummary[]): ExecutionSummary[] =>
  list.filter((e) => e.tool_id.startsWith(`${IDENTITY_CONNECTOR}.`));

/** Only a name that makes a valid handle can be offered; the backend allows exactly one handle per environment
 *  (its own setting) and refuses every other, so the UI does not need to know which. */
export const canProvisionIdentity = (agentName: string): boolean =>
  handleError(suggestHandle(agentName)) === null;

/** What a mailbox check tells the owner: how many messages were stored, and how many were already there. */
export const syncSummary = (r: { stored: number; duplicate: number }): string =>
  r.stored === 0 && r.duplicate === 0
    ? "Checked: no message could be stored from the mailbox."
    : `Checked: ${r.stored} new, ${r.duplicate} already stored.`;

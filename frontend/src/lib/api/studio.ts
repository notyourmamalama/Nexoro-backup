/** Master Studio access. The server decides who is staff (`GET /api/v1/admin/me`); the page only shows its answer. */

import { ApiError, apiBlob, apiFetch } from "./client";
import { workspaceName } from "./nexoro";

export type AdminMe = { user_id: string; is_platform_admin: boolean };
export type StudioAccess = { kind: "staff" } | { kind: "refused" } | { kind: "error" };

export const getAdminMe = () => apiFetch<AdminMe>("/api/v1/admin/me");

type ClientTerms = { name: string; status: "active" | "suspended"; token_limit: number | null };
/** An owner who already has an account (by user id), or one to invite by email. */
export type NewClient = ClientTerms & ({ owner_user_id: string } | { email: string });

export const createClient = (client: NewClient) =>
  apiFetch<{ tenant_id: string; name_saved: boolean }>(
    "email" in client ? "/api/v1/admin/tenants/invite" : "/api/v1/admin/tenants",
    { method: "POST", body: client },
  );

const EMAIL = /^[^@\s]{1,64}@[^@\s]{1,189}\.[^@\s.]{2,}$/;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const isId = (text: string): boolean => UUID.test(text);

/** The form's text as the request body, or why it cannot be sent. The server checks everything again. */
export function newClient(
  called: string,
  owner: string,
  status: string,
  limit: string,
): NewClient | string {
  const name = workspaceName(called);
  if (name === null) return "Give the client's name, 1 to 80 characters.";
  const id = owner.trim();
  const invite = id.includes("@");
  if (invite ? !EMAIL.test(id) : !UUID.test(id))
    return "Give the owner's email address, or the user id (a UUID) of an existing account.";
  if (status !== "active" && status !== "suspended") return "Choose a status.";
  const text = limit.trim();
  const token_limit = text === "" ? null : Number(text);
  if (token_limit !== null && !(Number.isInteger(token_limit) && token_limit >= 1))
    return "The token limit must be a whole number of at least 1, or empty for none.";
  return invite
    ? { name, email: id.toLowerCase(), status, token_limit }
    : { name, owner_user_id: id.toLowerCase(), status, token_limit };
}

/** Only an answer that says staff opens the shell. The server's refusal (403) is shown as a refusal; any other
 * failure shows nothing of Studio. (A 401 never reaches here: the API client has already ended the session.) */
export function studioAccess(outcome: unknown): StudioAccess {
  if (outcome instanceof ApiError) return { kind: outcome.status === 403 ? "refused" : "error" };
  if (outcome instanceof Error) return { kind: "error" };
  const me = outcome as Partial<AdminMe> | null;
  return me?.is_platform_admin === true ? { kind: "staff" } : { kind: "refused" };
}

export type StopScope = "all" | "tenant" | "agent";
export type StopRequest = { path: string; body: Record<string, unknown> };

export const getExecutionState = () => apiFetch<{ stopped: boolean }>("/api/v1/admin/execution");

/** 204 has no JSON body, so this uses the raw call. */
export const sendStop = async (request: StopRequest): Promise<void> => {
  await apiBlob(request.path, { method: "POST", body: request.body });
};

/** The form's text as a stop or resume request, or why it cannot be sent. `stop` false is a resume. The reason is
 * required (the server records it in the audit log); the server checks everything again. */
export function stopRequest(
  scope: StopScope,
  tenant: string,
  agent: string,
  stop: boolean,
  reason: string,
): StopRequest | string {
  const why = reason.trim();
  if (why === "" || why.length > 500) return "Give a reason of 1 to 500 characters.";
  const tenantId = tenant.trim().toLowerCase();
  const agentId = agent.trim().toLowerCase();
  if (scope === "all")
    return { path: "/api/v1/admin/execution/stop", body: { stopped: stop, reason: why } };
  if (!UUID.test(tenantId)) return "The client id must be a UUID.";
  if (scope === "tenant")
    return {
      path: `/api/v1/admin/tenants/${tenantId}/status`,
      body: { status: stop ? "suspended" : "active", reason: why },
    };
  if (!UUID.test(agentId)) return "The agent id must be a UUID.";
  return {
    path: `/api/v1/admin/tenants/${tenantId}/agents/${agentId}/stop`,
    body: { stopped: stop, reason: why },
  };
}

export type Specialist = {
  path: string;
  body: { name: string; description: string; instructions: string; tier: string; role: string };
};

export const addSpecialist = (request: Specialist) =>
  apiFetch<{ agent_id: string }>(request.path, { method: "POST", body: request.body });

const TIERS = ["nano", "worker", "boss"];

/** The form's text as a request to add a specialist under the client's Lead, or why it cannot be sent. The Lead is
 * found by the server, never named here. The server checks everything again. */
export function newSpecialist(
  tenant: string,
  name: string,
  description: string,
  instructions: string,
  tier: string,
  role: string,
): Specialist | string {
  const tenantId = tenant.trim().toLowerCase();
  if (!UUID.test(tenantId)) return "The client id must be a UUID.";
  const n = name.trim();
  if (n === "" || n.length > 100) return "Give a name of 1 to 100 characters.";
  const text = instructions.trim();
  if (text === "" || text.length > 8000) return "Give instructions of 1 to 8000 characters.";
  if (description.trim().length > 1000) return "The description can be up to 1000 characters.";
  if (role.trim().length > 100) return "The role can be up to 100 characters.";
  if (!TIERS.includes(tier)) return "Choose a tier.";
  return {
    path: `/api/v1/admin/tenants/${tenantId}/agents`,
    body: { name: n, description: description.trim(), instructions: text, tier, role: role.trim() },
  };
}

export type AgentVersion = {
  path: string;
  body: { instructions: string; tier: string; token_limit?: number; clear_token_limit?: boolean };
};

export const publishVersion = (request: AgentVersion) =>
  apiFetch<{ version: number }>(request.path, { method: "POST", body: request.body });

/** The form's text as a request to publish a new version of one agent (instructions and tier, and optionally set or
 * clear its token limit), or why it cannot be sent. The server checks everything again. */
export function newVersion(
  tenant: string,
  agent: string,
  instructions: string,
  tier: string,
  limit: string,
  clear: boolean,
): AgentVersion | string {
  const tenantId = tenant.trim().toLowerCase();
  const agentId = agent.trim().toLowerCase();
  if (!UUID.test(tenantId)) return "The client id must be a UUID.";
  if (!UUID.test(agentId)) return "The agent id must be a UUID.";
  const text = instructions.trim();
  if (text === "" || text.length > 8000) return "Give instructions of 1 to 8000 characters.";
  if (!TIERS.includes(tier)) return "Choose a tier.";
  const path = `/api/v1/admin/tenants/${tenantId}/agents/${agentId}/versions`;
  const body: AgentVersion["body"] = { instructions: text, tier };
  const typed = limit.trim();
  if (typed !== "" && clear) return "Set a token limit or clear it, not both.";
  if (clear) body.clear_token_limit = true;
  if (typed !== "") {
    const n = Number(typed);
    if (!(Number.isInteger(n) && n >= 1 && n <= 10 ** 12))
      return "The token limit must be a whole number from 1 to 1,000,000,000,000.";
    body.token_limit = n;
  }
  return { path, body };
}

export type SkillChange = { path: string; body?: { skill_id: string; version: number } };

export const assignSkill = (request: SkillChange) =>
  apiFetch<{ tools: string[] }>(request.path, { method: "POST", body: request.body });

/** 204 has no JSON body, so this uses the raw call. */
export const removeSkill = async (request: SkillChange): Promise<void> => {
  await apiBlob(request.path, { method: "DELETE" });
};

/** The form's text as a request to assign one skill version to an agent (`remove` false) or to remove the skill from
 * it (`remove` true), or why it cannot be sent. The server checks everything again. */
export function skillChange(
  tenant: string,
  agent: string,
  skill: string,
  version: string,
  remove: boolean,
): SkillChange | string {
  const tenantId = tenant.trim().toLowerCase();
  const agentId = agent.trim().toLowerCase();
  const skillId = skill.trim().toLowerCase();
  if (!UUID.test(tenantId)) return "The client id must be a UUID.";
  if (!UUID.test(agentId)) return "The agent id must be a UUID.";
  if (!UUID.test(skillId)) return "The skill id must be a UUID.";
  const path = `/api/v1/admin/tenants/${tenantId}/agents/${agentId}/skills`;
  if (remove) return { path: `${path}/${skillId}` };
  const n = Number(version.trim());
  if (version.trim() === "" || !(Number.isInteger(n) && n >= 1 && n <= 1_000_000))
    return "The skill version must be a whole number of at least 1.";
  return { path, body: { skill_id: skillId, version: n } };
}

export type Connect = {
  path: string;
  body: { connector_id: string; label: string; api_key: string; signing_secret?: string };
};

export const connectClient = (request: Connect) =>
  apiFetch<{ connection_id: string }>(request.path, { method: "POST", body: request.body });

/** The form's text as a request to connect a client's provider account with its API key, or why it cannot be sent.
 * The key goes in the request body only; the server checks it at the provider, seals it and never returns it. */
export function newConnection(
  tenant: string,
  connector: string,
  label: string,
  apiKey: string,
  signingSecret = "",
): Connect | string {
  const tenantId = tenant.trim().toLowerCase();
  const id = connector.trim();
  const name = label.trim();
  if (!UUID.test(tenantId)) return "The client id must be a UUID.";
  if (!/^[a-z][a-z0-9_-]{0,31}$/.test(id))
    return "The connector id is lowercase letters, digits, - or _.";
  if (name === "" || name.length > 100) return "Give a label of 1 to 100 characters.";
  const key = apiKey.trim();
  if (key.length < 8 || key.length > 500) return "The API key must be 8 to 500 characters.";
  const secret = signingSecret.trim();
  if (secret !== "" && (secret.length < 16 || secret.length > 200))
    return "The signing secret must be 16 to 200 characters.";
  return {
    path: `/api/v1/admin/tenants/${tenantId}/connections`,
    body: {
      connector_id: id,
      label: name,
      api_key: key,
      ...(secret === "" ? {} : { signing_secret: secret }),
    },
  };
}

export type MailboxRequest = {
  path: string;
  body: {
    connection_id: string;
    username: string;
    display_name: string;
    agent_id?: string;
    can_send: boolean;
  };
};

export const provisionMailbox = (request: MailboxRequest) =>
  apiFetch<{ channel_id: string; address: string }>(request.path, {
    method: "POST",
    body: request.body,
  });

/** The form's text as a request for a mailbox on a client's connection: shared, or dedicated to one agent (which
 * alone may be allowed to send). The server checks everything again. */
export function newMailbox(
  tenant: string,
  connection: string,
  username: string,
  displayName: string,
  agent: string,
  canSend: boolean,
): MailboxRequest | string {
  const tenantId = tenant.trim().toLowerCase();
  const connectionId = connection.trim().toLowerCase();
  const agentId = agent.trim().toLowerCase();
  const user = username.trim();
  const name = displayName.trim();
  if (!UUID.test(tenantId)) return "The client id must be a UUID.";
  if (!UUID.test(connectionId)) return "The connection id must be a UUID.";
  if (!/^[a-z0-9][a-z0-9._-]{0,63}$/.test(user))
    return "The mailbox name is lowercase letters, digits, . - or _ (up to 64).";
  if (name === "" || name.length > 100) return "Give a display name of 1 to 100 characters.";
  if (agentId !== "" && !UUID.test(agentId))
    return "The agent id must be a UUID, or empty for a shared mailbox.";
  if (canSend && agentId === "")
    return "Only a mailbox dedicated to an agent can be allowed to send.";
  return {
    path: `/api/v1/admin/tenants/${tenantId}/channels`,
    body: {
      connection_id: connectionId,
      username: user,
      display_name: name,
      ...(agentId === "" ? {} : { agent_id: agentId }),
      can_send: canSend,
    },
  };
}

export type Entitlements = {
  path: string;
  body: { mailboxes_enabled: boolean; max_agents: number | null };
};

export const setEntitlements = async (request: Entitlements): Promise<void> => {
  await apiBlob(request.path, { method: "PUT", body: request.body });
};

/** The form's text as a client's whole set of features and limits, or why it cannot be sent. An empty limit means no
 * limit. The server enforces them on the client's own requests and checks everything again. */
export function newEntitlements(
  tenant: string,
  mailboxes: boolean,
  maxAgents: string,
): Entitlements | string {
  const tenantId = tenant.trim().toLowerCase();
  if (!UUID.test(tenantId)) return "The client id must be a UUID.";
  const typed = maxAgents.trim();
  const max = typed === "" ? null : Number(typed);
  if (max !== null && !(Number.isInteger(max) && max >= 0 && max <= 1_000_000))
    return "The agent limit must be a whole number from 0 to 1,000,000, or empty for none.";
  return {
    path: `/api/v1/admin/tenants/${tenantId}/entitlements`,
    body: { mailboxes_enabled: mailboxes, max_agents: max },
  };
}

export type AccessChange = { method: "PUT" | "DELETE"; path: string; body?: { can_send: boolean } };

/** 204 has no JSON body, so this uses the raw call. */
export const sendAccess = async (request: AccessChange): Promise<void> => {
  await apiBlob(request.path, { method: request.method, body: request.body });
};

/** The form's text as a request to let one agent use a client's mailbox (optionally to send from it) or a connection,
 * or to take that away (`remove`), or why it cannot be sent. Approval of each message stays with a person; the server
 * checks everything again. */
export function accessChange(
  tenant: string,
  what: string,
  target: string,
  agent: string,
  remove: boolean,
  canSend: boolean,
): AccessChange | string {
  const tenantId = tenant.trim().toLowerCase();
  const targetId = target.trim().toLowerCase();
  const agentId = agent.trim().toLowerCase();
  if (!UUID.test(tenantId)) return "The client id must be a UUID.";
  if (what !== "mailbox" && what !== "connection") return "Choose a mailbox or a connection.";
  if (!UUID.test(targetId))
    return `The ${what === "mailbox" ? "mailbox" : "connection"} id must be a UUID.`;
  if (!UUID.test(agentId)) return "The agent id must be a UUID.";
  const path =
    what === "mailbox"
      ? `/api/v1/admin/tenants/${tenantId}/channels/${targetId}/agents/${agentId}`
      : `/api/v1/admin/tenants/${tenantId}/connections/${targetId}/grants/${agentId}`;
  if (remove) return { method: "DELETE", path };
  return what === "mailbox"
    ? { method: "PUT", path, body: { can_send: canSend } }
    : { method: "PUT", path };
}

/** A whole number from `low` to 1,000,000, null for an empty field (no limit), or undefined when it is neither. */
function limitOf(text: string, low: number): number | null | undefined {
  if (text.trim() === "") return null;
  const n = Number(text);
  return Number.isInteger(n) && n >= low && n <= 1_000_000 ? n : undefined;
}

const PLAN_CODE = /^[a-z][a-z0-9_-]{0,49}$/;

export type Plan = {
  path: string;
  body: {
    name: string;
    mailboxes_enabled: boolean;
    max_agents: number | null;
    max_desktops: number | null;
    max_concurrent_tasks: number | null;
    active: boolean;
  };
};

export const savePlan = async (request: Plan): Promise<void> => {
  await apiBlob(request.path, { method: "PUT", body: request.body });
};

/** The form's text as a catalog plan (the whole plan each time), or why it cannot be sent. */
export function newPlan(
  code: string,
  name: string,
  mailboxes: boolean,
  limits: { agents: string; desktops: string; tasks: string },
  active: boolean,
): Plan | string {
  const id = code.trim();
  if (!PLAN_CODE.test(id))
    return "The plan code starts with a lowercase letter, then lowercase letters, digits, - or _ (up to 50).";
  const title = name.trim();
  if (title === "" || title.length > 100) return "Give a plan name of 1 to 100 characters.";
  const agents = limitOf(limits.agents, 0);
  const desktops = limitOf(limits.desktops, 0);
  const tasks = limitOf(limits.tasks, 1);
  if (agents === undefined || desktops === undefined || tasks === undefined)
    return "Each limit must be a whole number up to 1,000,000 (tasks at least 1), or empty for none.";
  return {
    path: `/api/v1/admin/plans/${id}`,
    body: {
      name: title,
      mailboxes_enabled: mailboxes,
      max_agents: agents,
      max_desktops: desktops,
      max_concurrent_tasks: tasks,
      active,
    },
  };
}

export type Subscription = {
  path: string;
  body: { plan: string; state: string };
};

export const saveSubscription = async (request: Subscription): Promise<void> => {
  await apiBlob(request.path, { method: "PUT", body: request.body });
};

/** The form's text as a client's plan and state, or why it cannot be sent. */
export function newSubscription(
  tenant: string,
  plan: string,
  state: string,
): Subscription | string {
  const tenantId = tenant.trim().toLowerCase();
  if (!UUID.test(tenantId)) return "The client id must be a UUID.";
  if (!PLAN_CODE.test(plan.trim())) return "Give the code of a plan in the catalog.";
  if (!["active", "canceled"].includes(state)) return "Choose whether the contract is active.";
  return {
    path: `/api/v1/admin/tenants/${tenantId}/subscription`,
    body: { plan: plan.trim(), state },
  };
}

/** A client's plan as it is now. No subscription: no plan was set. No limits: everything is allowed. */
export type ClientPlan = {
  workspace: "active" | "suspended";
  subscription: {
    plan: string;
    state: string;
    /** the subscription, not a person, closed the workspace */
    suspended_workspace: boolean;
  } | null;
  limits: Omit<Plan["body"], "name" | "active"> | null;
};
export type CatalogPlan = Plan["body"] & { code: string };

/** Both reads are audited, so call them when a page opens or after a change, never on a timer. */
export const getClientPlan = (tenant: string) =>
  apiFetch<ClientPlan>(`/api/v1/admin/tenants/${tenant}/subscription`);
export const listPlans = () => apiFetch<CatalogPlan[]>("/api/v1/admin/plans");

/** Lists the client for the worker; refused when it already is. Needed only after a failed creation. */
export const enrolWorker = async (tenant: string): Promise<void> => {
  await apiBlob(`/api/v1/admin/tenants/${tenant}/dispatch`, { method: "POST" });
};

/** One page of the platform's workspaces, newest first, and how many there are. The server never sends the owner. */
export type WorkspaceList = {
  active: number;
  suspended: number;
  tenants: ClientRow[];
};
export type ClientRow = {
  id: string;
  name: string | null;
  status: "active" | "suspended";
  created_at: string;
};

/** Every read is audited, so call it when a page opens or on request, never on a timer. */
export const listWorkspaces = (status: string, limit: number, offset: number, only?: string) => {
  const query = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (status !== "all") query.set("status", status);
  if (only) query.set("tenant_id", only);
  return apiFetch<WorkspaceList>(`/api/v1/admin/tenants?${query}`);
};

/** The whole list for a search, as the server cannot search by name. `read` is there for the test.
 * shortcut: one audited read per 100 clients, let the server search past some 1,000 clients. */
export const everyWorkspace = async (status: string, read = listWorkspaces) => {
  const found = new Map<string, ClientRow>(); // a client created meanwhile moves rows to the next page: no doubles
  for (let offset = 0; ; offset += 100) {
    const page = await read(status, 100, offset);
    for (const row of page.tenants) found.set(row.id, row);
    if (page.tenants.length < 100) return { ...page, tenants: [...found.values()] };
  }
};

export const matchingClients = (rows: ClientRow[], text: string) => {
  const part = text.trim().toLowerCase();
  return rows.filter((r) => r.id.includes(part) || r.name?.toLowerCase().includes(part));
};

export const renameClient = async (tenant: string, name: string): Promise<void> => {
  await apiBlob(`/api/v1/admin/tenants/${tenant}/name`, { method: "PUT", body: { name } });
};

export type MonitoredAgent = {
  id: string;
  coordinator: boolean;
  lifecycle: string;
  enabled: boolean;
  staff_stopped: boolean;
  created_at: string;
};
export type MonitoredTask = {
  id: string;
  agent_id: string | null;
  status: string;
  error_code: string | null;
  attempts: number;
  max_attempts: number;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
};
export type TenantMonitor = {
  agents: MonitoredAgent[];
  queue: Record<string, number>;
  errors: Record<string, number>;
  recent: MonitoredTask[];
  /** `quantity` is a decimal string: the server sends exact decimals. */
  usage: { agent_id: string | null; category: string; unit: string; quantity: string }[];
};
export type TaskMonitor = {
  task: {
    id: string;
    status: string;
    error_code: string | null;
    attempts: number;
    max_attempts: number;
  };
  steps: { id: string; step_order: number; status: string; error_code: string | null }[];
  events: { seq: number; type: string; created_at: string }[];
};

export const getTenantMonitor = (path: string) => apiFetch<TenantMonitor>(path);
export const getTaskMonitor = (path: string) => apiFetch<TaskMonitor>(path);

/** The path to read a client's overview, or one of its tasks when `task` is given, or why it cannot be asked. Staff see
 * metadata only (states, codes, counts); the server never sends the client's own words and checks everything again. */
export function monitorPath(tenant: string, window: string, task = ""): string {
  const tenantId = tenant.trim().toLowerCase();
  if (!UUID.test(tenantId)) return "";
  const base = `/api/v1/admin/tenants/${tenantId}`;
  if (task.trim() !== "")
    return UUID.test(task.trim().toLowerCase()) ? `${base}/tasks/${task.trim().toLowerCase()}` : "";
  const size = Number(window.trim() === "" ? "50" : window);
  return Number.isInteger(size) && size >= 1 && size <= 100
    ? `${base}/monitoring?window=${size}`
    : "";
}

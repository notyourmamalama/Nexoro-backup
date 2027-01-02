/** Typed calls for the customer's task history and task detail. Only the fields a customer is shown are typed here:
 * the API returns more (internal messages and inputs), and the screens read only a chat request's own words. */

import { apiBlob, apiFetch } from "./client";
import type { emailTask } from "@/lib/api/email";
import type { TaskResult, TaskStatus } from "@/lib/api/nexoro";

export type Task = {
  id: string;
  title: string;
  description: string;
  /** read only for the agent an unassigned draft task was made for */
  input?: { intended_agent_id?: unknown };
  status: TaskStatus;
  agent_id: string | null;
  /** the tools it may use; `computer.` ones mean it works on a desktop */
  tool_scope?: string[];
  parent_task_id: string | null;
  conversation_id: string | null;
  origin: "api" | "delegation" | "connector";
  delegated_by_agent_id?: string | null;
  idempotency_key: string | null;
  error_code: string | null;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  completed_at: string | null;
};
export type TaskEvent = {
  seq: number;
  task_id: string;
  type: string;
  agent_id: string | null;
  data: Record<string, string>;
  created_at: string;
};
export type Step = {
  id: string;
  step_order: number;
  title: string;
  /** read only for a chat request, whose words are here */
  input?: { model?: { prompt?: unknown } };
  status: "pending" | "running" | "completed" | "failed" | "cancelled" | "awaiting_approval";
  agent_id: string | null;
  error_code: string | null;
  started_at: string | null;
  completed_at: string | null;
};
export type Approval = {
  id: string;
  task_id: string;
  agent_id: string;
  connection_id: string;
  tool_id: string;
  /** Exactly what will run if approved: shown to the person deciding. */
  payload: Record<string, unknown>;
  payload_digest: string;
  status: "pending" | "approved" | "rejected" | "expired" | "revoked" | "consumed";
  requested_by: string;
  decided_by: string | null;
  decided_at: string | null;
  decision_reason: string | null;
  consumed_at: string | null;
  expires_at: string;
  created_at: string;
};

const base = (t: string) => `/api/v1/client/tenants/${encodeURIComponent(t)}`;

export const listTasks = (t: string, limit = 100) =>
  apiFetch<Task[]>(`${base(t)}/tasks?limit=${limit}`);
export const createTask = (t: string, body: ReturnType<typeof emailTask>) =>
  apiFetch<Task>(`${base(t)}/tasks`, { method: "POST", body });
export const PAGE_SIZE = 50;
/** One page of what the customer asked for, newest first. `before` is the last id already shown. */
export const listTaskPage = (
  t: string,
  { q = "", statuses = [], before }: { q?: string; statuses?: TaskStatus[]; before?: string },
) => {
  const params = new URLSearchParams({ limit: String(PAGE_SIZE), customer_only: "true" });
  if (q) params.set("q", q);
  for (const s of statuses) params.append("status", s);
  if (before) params.set("before", before);
  return apiFetch<Task[]>(`${base(t)}/tasks?${params}`);
};
export const getTask = (t: string, id: string) => apiFetch<Task>(`${base(t)}/tasks/${id}`);
/** Gives a waiting task to an agent, which starts it. The server checks the agent may do it. */
export const assignTask = (t: string, id: string, agentId: string) =>
  apiFetch<Task>(`${base(t)}/tasks/${id}/assign`, { method: "POST", body: { agent_id: agentId } });
export const getTaskResult = (t: string, id: string) =>
  apiFetch<TaskResult>(`${base(t)}/tasks/${id}/result`);
export const listTaskEvents = (t: string, id: string) =>
  apiFetch<TaskEvent[]>(`${base(t)}/tasks/${id}/events?limit=200`);
export const listTaskApprovals = (t: string, id: string) =>
  apiFetch<Approval[]>(`${base(t)}/approvals?task_id=${id}&limit=50`);
export const listPendingApprovals = (t: string) =>
  apiFetch<Approval[]>(`${base(t)}/approvals?status=pending&limit=100`);
/** The newest approval records of any state. */
export const listRecentApprovals = (t: string) =>
  apiFetch<Approval[]>(`${base(t)}/approvals?limit=50`);
/** Approved actions that were carried out, newest first. */
export const listUsedApprovals = (t: string) =>
  apiFetch<Approval[]>(`${base(t)}/approvals?status=consumed&limit=100`);
/** The screen a waiting click or text applies to, taken now. Never cached. */
export const getApprovalScreen = (t: string, id: string) =>
  apiBlob(`${base(t)}/approvals/${id}/screen`);
/** What is on a running desktop task's screen, taken now. Never cached. */
export const getTaskScreen = (t: string, id: string) => apiBlob(`${base(t)}/tasks/${id}/screen`);
export type Control = {
  status: TaskStatus;
  /** while paused: it ends if nobody lets it continue before this */
  until: string | null;
  /** the person who uses its computer now */
  controller: string | null;
};
export type ControlAction =
  | { do: "click"; x: number; y: number }
  | { do: "type"; text: string }
  | { do: "key"; key: "Enter" | "Tab" | "Backspace" }
  | { do: "scroll"; direction: "up" | "down" };
export type TaskPicture = {
  id: string;
  /** why it was kept: behind a question, after a change, or the newest look */
  moment: "asked" | "after" | "seen";
  width: number;
  height: number;
  taken_at: string;
};
export type TaskPictures = { pictures: TaskPicture[]; missing: number; keep_days: number };
const pictures = (t: string, id: string) => `${base(t)}/tasks/${id}/pictures`;
/** The pictures kept of an agent's work on its computer. */
export const listTaskPictures = (t: string, id: string) => apiFetch<TaskPictures>(pictures(t, id));
export const getTaskPicture = (t: string, id: string, picture: string) =>
  apiBlob(`${pictures(t, id)}/${picture}`);
/** For good; only an owner may. The answer has no body, so it is not read as JSON. */
export const deleteTaskPictures = (t: string, id: string) =>
  apiBlob(pictures(t, id), { method: "DELETE" });
const control = (t: string, id: string) => `${base(t)}/tasks/${id}`;
export const getControl = (t: string, id: string) => apiFetch<Control>(`${control(t, id)}/control`);
/** Asks the agent to stop after what it is doing now; the task is `paused` once it has. */
export const pauseTask = (t: string, id: string) =>
  apiFetch<unknown>(`${control(t, id)}/pause`, { method: "POST" });
/** Ends the task, and what it gave to other agents, for good. */
export const cancelTask = (t: string, id: string) =>
  apiFetch<Task>(`${control(t, id)}/cancel`, { method: "POST" });
/** Lets the agent continue; also how a person gives its computer back. */
export const resumeTask = (t: string, id: string) =>
  apiFetch<Control>(`${control(t, id)}/resume`, { method: "POST" });
export const takeControl = (t: string, id: string) =>
  apiFetch<Control>(`${control(t, id)}/control`, { method: "POST" });
/** One action on the computer; the answer is its screen afterwards. */
export const controlAction = (t: string, id: string, body: ControlAction) =>
  apiBlob(`${control(t, id)}/control/action`, { method: "POST", body });
/** Decides THIS exact action: the digest is the one the person was shown. */
export const decideApproval = (
  t: string,
  id: string,
  decision: "approve" | "reject",
  payload_digest: string,
  reason: string | null,
) =>
  apiFetch<Approval>(`${base(t)}/approvals/${id}/${decision}`, {
    method: "POST",
    body: { payload_digest, reason },
  });
export const listTaskSteps = (t: string, id: string) =>
  apiFetch<Step[]>(`${base(t)}/tasks/${id}/steps`);

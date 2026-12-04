/** Typed calls for the customer's task history and task detail. Only the fields a customer is shown are typed here:
 * the API returns more (the task input, internal messages), and none of it is read by the screens. */

import { apiFetch } from "@/lib/api/client";
import type { TaskResult, TaskStatus } from "@/lib/api/nexoro";

export type Task = {
  id: string;
  title: string;
  description: string;
  status: TaskStatus;
  agent_id: string | null;
  parent_task_id: string | null;
  conversation_id: string | null;
  origin: "api" | "delegation" | "connector";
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
  tool_id: string;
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
export const getTask = (t: string, id: string) => apiFetch<Task>(`${base(t)}/tasks/${id}`);
export const getTaskResult = (t: string, id: string) =>
  apiFetch<TaskResult>(`${base(t)}/tasks/${id}/result`);
export const listTaskEvents = (t: string, id: string) =>
  apiFetch<TaskEvent[]>(`${base(t)}/tasks/${id}/events?limit=200`);
export const listTaskApprovals = (t: string, id: string) =>
  apiFetch<Approval[]>(`${base(t)}/approvals?task_id=${id}&limit=50`);
export const listTaskSteps = (t: string, id: string) =>
  apiFetch<Step[]>(`${base(t)}/tasks/${id}/steps`);

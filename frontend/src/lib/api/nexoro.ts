/** Typed calls for the customer journey: who am I, my team, a conversation, a task's progress and result. */

import { apiBlob, apiFetch, ApiError } from "./client";
import type { FileInfo } from "./files";

export type Membership = { tenant_id: string; role: "owner" | "member" | "viewer" };
export type Me = { user_id: string; memberships: Membership[] };

export type Agent = {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  coordinator: boolean;
  role?: string;
  lifecycle?: "active" | "retired";
  parent_agent_id?: string | null;
  instructions?: string;
};
export type Conversation = {
  id: string;
  title: string | null;
  agent_id: string | null;
  /** the customer it is about, when it is about one */
  subject_ref?: string | null;
  message_count: number;
  created_at: string;
  last_message_at?: string | null;
};
export type Message = {
  id: string;
  seq: number;
  role: "customer" | "staff" | "agent" | "system";
  agent_id: string | null;
  content: string;
  created_at: string;
  task_id: string | null;
  attachments?: FileInfo[];
};
export type Turn = { message: Message; task_id: string | null; replayed: boolean };

export type TaskStatus =
  | "pending"
  | "queued"
  | "running"
  | "retrying"
  | "awaiting_approval"
  | "paused"
  | "completed"
  | "failed"
  | "cancelled";
export type Phase =
  "queued" | "planning" | "working" | "consolidating" | "completed" | "failed" | "cancelled";

export type ChildProgress = {
  task_id: string;
  agent_name: string | null;
  title: string;
  status: TaskStatus;
  error_code: string | null;
  attempts: number;
};
export type TaskProgress = {
  schema_version: number;
  task_id: string;
  mode: "direct" | "delegated";
  phase: Phase;
  status: TaskStatus;
  error_code: string | null;
  agent_name: string | null;
  children: ChildProgress[];
  consolidation_task_id: string | null;
  consolidation_status: TaskStatus | null;
  updated_at: string;
};
export type ChildResult = {
  task_id: string;
  agent_name: string | null;
  title: string;
  status: TaskStatus;
  error_code: string | null;
  text: string | null;
};
export type TaskResult = {
  schema_version: number;
  task_id: string;
  state: "pending" | "completed" | "failed" | "cancelled";
  mode: "direct" | "delegated";
  answer: string | null;
  complete: boolean | null;
  coverage: string | null;
  reasons: string[];
  children: ChildResult[];
  /** company documents the agents had in front of them; missing from an older server */
  documents?: { id: string; title: string }[];
  error_code: string | null;
};

const tenant = (id: string) => `/api/v1/client/tenants/${encodeURIComponent(id)}`;

export const getMe = () => apiFetch<Me>("/api/v1/me");

/** Null until someone gives the workspace a name. */
export const getWorkspaceName = async (t: string): Promise<string | null> =>
  (await apiFetch<{ name: string | null }>(`${tenant(t)}/profile`)).name;
/** Only an owner may; 204 has no JSON body, so this uses the raw call. */
export const renameWorkspace = async (t: string, name: string): Promise<void> => {
  await apiBlob(`${tenant(t)}/profile`, { method: "PUT", body: { name } });
};
export const workspaceLabel = (name: string | null | undefined, id: string): string =>
  name ?? `Workspace ${id.slice(0, 8)}`;
/** A name as it will be stored, or null when it has the wrong length. The server checks the characters. */
export function workspaceName(text: string): string | null {
  const name = text.trim();
  return name !== "" && [...name].length <= 80 ? name : null;
}
export const listAgents = (t: string) => apiFetch<Agent[]>(`${tenant(t)}/agents`);
/** `text` is the first message: the server makes the chat's name of it. Without it, the first message sent does. */
export const createConversation = (t: string, agentId: string, text?: string) =>
  apiFetch<Conversation>(`${tenant(t)}/conversations`, {
    method: "POST",
    // by character: half an emoji at the end would be refused
    body: { agent_id: agentId, title: text && [...text].slice(0, 200).join("") },
  });
/** The newest 50, or the 50 before message number `before`. */
export const listMessages = (t: string, c: string, before?: number) =>
  apiFetch<Message[]>(
    `${tenant(t)}/conversations/${c}/messages${before ? `?before_seq=${before}` : ""}`,
  );
export const sendTurn = (
  t: string,
  c: string,
  content: string,
  key: string,
  files: string[] = [],
) =>
  apiFetch<Turn>(`${tenant(t)}/conversations/${c}/turns`, {
    method: "POST",
    body: { content, idempotency_key: key, attachment_ids: files },
  });
/** Whether this server takes files at all. Not knowing counts as no: the button is only shown when it works. */
export const uploadsAllowed = (t: string) =>
  apiFetch<{ allowed: boolean }>(`${tenant(t)}/uploads`).then(
    (answer) => answer.allowed === true,
    () => false,
  );
export const uploadFile = (t: string, c: string, file: File) =>
  apiFetch<FileInfo>(
    `${tenant(t)}/conversations/${c}/files?filename=${encodeURIComponent(file.name)}`,
    {
      method: "POST",
      body: file,
    },
  );
/** 503 means the server has no file storage, so there are no files to list; any other failure is reported. */
export const listFiles = (t: string, c: string) =>
  apiFetch<FileInfo[]>(`${tenant(t)}/conversations/${c}/files`).catch((error: unknown) => {
    if (error instanceof ApiError && error.status === 503) return [];
    throw error;
  });
export const getFile = (t: string, id: string) => apiFetch<FileInfo>(`${tenant(t)}/files/${id}`);
export const removeFile = (t: string, id: string) =>
  apiFetch<FileInfo>(`${tenant(t)}/files/${id}`, { method: "DELETE" });
export const downloadFile = (t: string, id: string) => apiBlob(`${tenant(t)}/files/${id}/content`);
export const getProgress = (t: string, task: string) =>
  apiFetch<TaskProgress>(`${tenant(t)}/tasks/${task}/progress`);
export const getResult = (t: string, task: string) =>
  apiFetch<TaskResult>(`${tenant(t)}/tasks/${task}/result`);

export const isFinished = (phase: Phase) =>
  phase === "completed" || phase === "failed" || phase === "cancelled";

/** What the customer reads for each phase. */
export const PHASE_TEXT: Record<Phase, string> = {
  queued: "Waiting for the Lead Agent to pick this up",
  planning: "The Lead Agent is planning the work",
  working: "Specialists are working",
  consolidating: "The Lead Agent is writing the final answer",
  completed: "Done",
  failed: "This could not be completed",
  cancelled: "This was cancelled",
};

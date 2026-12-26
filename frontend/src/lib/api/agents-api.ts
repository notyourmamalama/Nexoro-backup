/** Network calls for the Agent Workspace: reads, plus create/assign/remove skills and the external identity (connect a key, create a mailbox, check mail). The backend checks every role. */

import { apiBlob, apiFetch } from "@/lib/api/client";
import type {
  AgentIdentity,
  AssignedSkill,
  Connection,
  Connector,
  InboundEvent,
  NewSkill,
  Skill,
  TaskRow,
  Tool,
  ToolAccess,
} from "@/lib/api/agents";
import { skillBody } from "@/lib/api/agents";
import type { Assignment, ChannelRow } from "@/lib/api/email";

const tenant = (id: string) => `/api/v1/client/tenants/${encodeURIComponent(id)}`;
export const listAgentSkills = (t: string, agent: string) =>
  apiFetch<AssignedSkill[]>(`${tenant(t)}/agents/${agent}/skills`);
export const listAgentTools = (t: string, agent: string) =>
  apiFetch<ToolAccess[]>(`${tenant(t)}/agents/${agent}/tools`);
export const listTools = (t: string) => apiFetch<Tool[]>(`${tenant(t)}/tools`);
export const listConnectors = (t: string) => apiFetch<Connector[]>(`${tenant(t)}/connectors`);
export const listConnections = (t: string) => apiFetch<Connection[]>(`${tenant(t)}/connections`);
export const listTasks = (t: string, query: { agent_id?: string; limit?: number } = {}) => {
  const q = new URLSearchParams({ limit: String(query.limit ?? 50) });
  if (query.agent_id) q.set("agent_id", query.agent_id);
  return apiFetch<TaskRow[]>(`${tenant(t)}/tasks?${q}`);
};

export const listSkills = (t: string) => apiFetch<Skill[]>(`${tenant(t)}/skills`);
export const createSkill = (t: string, s: NewSkill) =>
  apiFetch<Skill>(`${tenant(t)}/skills`, { method: "POST", body: skillBody(s) });
export const assignSkill = (t: string, agent: string, skill: Skill) =>
  apiFetch<AssignedSkill>(`${tenant(t)}/agents/${agent}/skills`, {
    method: "POST",
    body: { skill_id: skill.id, version: skill.latest_version },
  });
// 204 has no JSON body, so this uses the raw call.
export const unassignSkill = (t: string, agent: string, skillId: string) =>
  apiBlob(`${tenant(t)}/agents/${agent}/skills/${skillId}`, { method: "DELETE" });

export const getIdentity = (t: string, agent: string) =>
  apiFetch<AgentIdentity>(`${tenant(t)}/agents/${agent}/identity`);
export const connectIdentity = (t: string, label: string, apiKey: string) =>
  apiFetch<Connection>(`${tenant(t)}/connections/api-key`, {
    method: "POST",
    body: { connector_id: "agentidentity", label, api_key: apiKey },
  });
export const listChannels = (t: string) => apiFetch<ChannelRow[]>(`${tenant(t)}/channels`);
export const listChannelAgents = (t: string, channel: string) =>
  apiFetch<Assignment[]>(`${tenant(t)}/channels/${channel}/assignments`);
export const provisionMailbox = (
  t: string,
  body: { connection_id: string; agent_id: string; username: string; display_name: string },
) => apiFetch<{ id: string }>(`${tenant(t)}/channels`, { method: "POST", body });
export const syncMailbox = (t: string, channel: string) =>
  apiFetch<{ stored: number; duplicate: number }>(`${tenant(t)}/channels/${channel}/sync`, {
    method: "POST",
  });
export const listInbound = (t: string, channel: string) =>
  apiFetch<InboundEvent[]>(`${tenant(t)}/channels/${channel}/events?limit=10`);

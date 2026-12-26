/** Turning a chat answer into an email the owner writes to: one task holding one fixed send step. Nothing here sends;
 * the server pauses that step until an owner approves its exact content. Pure, so it is easy to test. */

import type { ToolAccess } from "@/lib/api/agents";
import type { Agent } from "@/lib/api/nexoro";

// shortcut: Agent Identity mailboxes only; add AgentMail and Gmail here when a client uses one for new emails.
export const SEND_TOOL = "agentidentity.send_message";
const EMAIL = /^[^\s@<>,;"\\]{1,64}@[^\s@<>,;"\\]{1,190}$/; // the send tool's own rule
const MAX_BYTES = 19_000; // the server stores a step of at most 20,000 bytes of escaped JSON

export type ChannelRow = {
  id: string;
  connection_id: string;
  address: string;
  status: "active" | "deactivated";
};
export type Assignment = { agent_id: string; can_send: boolean };
export type Mailbox = {
  agentId: string;
  agentName: string;
  address: string;
  connectionId: string;
  skillId: string;
};
export type EmailDraft = { to: string; subject: string; text: string };

/** The agents with sending switched on for this mailbox. */
export const senders = (channel: ChannelRow, assigned: Assignment[], agents: Agent[]): Agent[] =>
  channel.status !== "active"
    ? []
    : agents.filter(
        (a) =>
          a.enabled &&
          a.lifecycle !== "retired" &&
          assigned.some((x) => x.agent_id === a.id && x.can_send),
      );

/** That agent's mailbox, if it also holds a skill to send from this mailbox's own account. */
export function mailbox(agent: Agent, channel: ChannelRow, tools: ToolAccess[]): Mailbox | null {
  const connectionId = channel.connection_id;
  const tool = tools.find(
    (t) => t.tool_id === SEND_TOOL && t.available && t.connection_ids.includes(connectionId),
  );
  return tool
    ? {
        agentId: agent.id,
        agentName: agent.name,
        address: channel.address,
        connectionId,
        skillId: tool.skill_id,
      }
    : null;
}

export function emailError(d: EmailDraft): string | null {
  if (!EMAIL.test(d.to.trim())) return "Enter one email address.";
  if (!d.subject.trim()) return "Give the email a subject.";
  if (!d.text.trim()) return "Write the message.";
  const escaped = JSON.stringify(d.text).replace(/[^\x00-\x7f]/g, "\\u0000");
  return escaped.length > MAX_BYTES ? "This message is too long to send. Please shorten it." : null;
}

/** The task's one step is the exact email. `key` makes a repeated press the same task, not a second email. */
export const emailTask = (box: Mailbox, d: EmailDraft, conversationId: string, key: string) => ({
  title: `Email: ${d.subject.trim()}`,
  agent_id: box.agentId,
  conversation_id: conversationId,
  max_attempts: 1,
  idempotency_key: `email:${key}`,
  tool_scope: [SEND_TOOL],
  steps: [
    {
      title: "Send the email",
      input: {
        tool_call: {
          tool_id: SEND_TOOL,
          connection_id: box.connectionId,
          skill_id: box.skillId,
          input: {
            to: [d.to.trim()],
            subject: d.subject.trim(),
            text: d.text.trim(),
            channel: box.address,
          },
        },
      },
    },
  ],
});

/** An approval that is a plain email, for reading. Anything unexpected in it returns null, so it is shown raw. */
export function readableEmail(
  toolId: string,
  payload: Record<string, unknown>,
): { to: string; subject: string; text: string } | null {
  const { to, subject, text, inbox_id, ...rest } = payload;
  return toolId === SEND_TOOL &&
    Array.isArray(to) &&
    to.every((x) => typeof x === "string") &&
    typeof subject === "string" &&
    typeof text === "string" &&
    typeof inbox_id === "string" &&
    Object.keys(rest).length === 0
    ? { to: to.join(", "), subject, text }
    : null;
}

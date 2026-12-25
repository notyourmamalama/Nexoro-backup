import { describe, expect, it } from "vitest";

import { emailError, emailTask, readableEmail, SEND_TOOL, sendingMailboxes } from "./email";

const agent = { id: "g1", name: "Research", enabled: true, lifecycle: "active" } as never;
const channel = {
  channel_id: "ch1",
  kind: "email",
  address: "bot@x.example",
  shared: false,
  status: "active" as const,
  can_send: true,
};
const tool = {
  tool_id: SEND_TOOL,
  skill_id: "s1",
  skill_version: 1,
  available: true,
  reason: "ok" as const,
  connection_ids: ["c1"],
};
const rows = [{ id: "ch1", connection_id: "c1" }];
const box = {
  agentId: "g1",
  agentName: "Research",
  address: "bot@x.example",
  connectionId: "c1",
  skillId: "s1",
};
const draft = { to: " jane@example.com ", subject: " Hello ", text: "Hi Jane" };

describe("emailing an answer", () => {
  it("offers a mailbox only when the agent may really send from it", () => {
    expect(sendingMailboxes(agent, { channels: [channel], tools: [tool] }, rows)).toEqual([box]);
    for (const [who, c, t] of [
      [agent, { ...channel, can_send: false }, tool],
      [agent, { ...channel, status: "deactivated" as const }, tool],
      [agent, channel, { ...tool, available: false }],
      [agent, channel, { ...tool, connection_ids: ["other"] as string[] }],
      [agent, channel, { ...tool, tool_id: "agentidentity.create_draft" }],
      [{ ...(agent as object), enabled: false } as never, channel, tool],
      [{ ...(agent as object), lifecycle: "retired" } as never, channel, tool],
    ] as const)
      expect(sendingMailboxes(who, { channels: [c], tools: [t] }, rows)).toEqual([]);
  });

  it("checks the address, subject and message", () => {
    expect(emailError(draft)).toBeNull();
    for (const to of ["", "jane", "a@b.example, c@d.example", "a@b.example c@d.example"])
      expect(emailError({ ...draft, to })).toBe("Enter one email address.");
    expect(emailError({ ...draft, subject: " " })).toContain("subject");
    expect(emailError({ ...draft, text: "\n" })).toContain("message");
    expect(emailError({ ...draft, text: "a".repeat(18_000) })).toBeNull();
    expect(emailError({ ...draft, text: "é".repeat(4_000) })).toContain("too long");
  });

  it("asks for exactly one send, with only the send tool and a key that repeats safely", () => {
    const task = emailTask(box, draft, "conv", "k1");
    expect(task).toMatchObject({
      agent_id: "g1",
      conversation_id: "conv",
      max_attempts: 1,
      idempotency_key: "email:k1",
      tool_scope: [SEND_TOOL],
    });
    expect(task.steps).toHaveLength(1);
    expect(task.steps[0].input.tool_call.input).toEqual({
      to: ["jane@example.com"],
      subject: "Hello",
      text: "Hi Jane",
      channel: "bot@x.example",
    });
    expect(emailTask(box, draft, "conv", "k1")).toEqual(task);
  });

  it("reads an approval as an email only when it holds nothing else", () => {
    const payload = { to: ["a@x.example"], subject: "S", text: "T", inbox_id: "i" };
    expect(readableEmail(SEND_TOOL, payload)).toEqual({
      to: "a@x.example",
      subject: "S",
      text: "T",
    });
    expect(readableEmail(SEND_TOOL, { ...payload, bcc: ["x@y.example"] })).toBeNull();
    expect(readableEmail("slack.send_message", payload)).toBeNull();
  });
});

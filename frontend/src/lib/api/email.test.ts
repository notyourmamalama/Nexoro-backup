import { describe, expect, it } from "vitest";

import { emailError, emailTask, readableEmail, SEND_TOOL, mailbox, senders } from "./email";

const agent = { id: "g1", name: "Research", enabled: true, lifecycle: "active" } as never;
const channel = {
  id: "ch1",
  connection_id: "c1",
  address: "bot@x.example",
  status: "active" as const,
};
const assigned = [{ agent_id: "g1", can_send: true }];
const tool = {
  tool_id: SEND_TOOL,
  skill_id: "s1",
  skill_version: 1,
  available: true,
  reason: "ok" as const,
  connection_ids: ["c1"],
};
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
    expect(senders(channel, assigned, [agent])).toEqual([agent]);
    expect(senders({ ...channel, status: "deactivated" }, assigned, [agent])).toEqual([]);
    expect(senders(channel, [{ agent_id: "g1", can_send: false }], [agent])).toEqual([]);
    expect(senders(channel, [{ agent_id: "g2", can_send: true }], [agent])).toEqual([]);
    for (const over of [{ enabled: false }, { lifecycle: "retired" }])
      expect(senders(channel, assigned, [{ ...(agent as object), ...over } as never])).toEqual([]);

    expect(mailbox(agent, channel, [tool])).toEqual(box);
    for (const over of [
      { available: false },
      { connection_ids: ["other"] },
      { tool_id: "agentidentity.create_draft" },
    ])
      expect(mailbox(agent, channel, [{ ...tool, ...over }])).toBeNull();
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

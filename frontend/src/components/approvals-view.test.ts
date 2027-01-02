import { createElement, type ComponentProps } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import type { Approval } from "../lib/api/tasks";
import { ApprovalsView, type Inbox } from "./approvals-view";

const NOW = Date.parse("2026-12-05T12:00:00Z");
const approval = (over: Partial<Approval> = {}): Approval => ({
  id: "a1",
  task_id: "t1",
  agent_id: "g1",
  connection_id: "c1",
  tool_id: "slack.post_message",
  payload: { text: "EXACT-PAYLOAD" },
  payload_digest: "d",
  status: "pending",
  requested_by: "service",
  decided_by: null,
  decided_at: null,
  decision_reason: null,
  consumed_at: null,
  expires_at: "2026-12-05T13:00:00Z",
  created_at: "2026-12-05T11:00:00Z",
  ...over,
});
const inbox = (over: Partial<Inbox> = {}): Inbox => ({
  pending: [approval()],
  recent: [],
  replies: [],
  agents: [{ id: "g1", name: "Support" } as Inbox["agents"][number]],
  tasks: [{ id: "t1", title: "Tell the team" } as Inbox["tasks"][number]],
  connections: [{ id: "c1", label: "Team chat", connector_id: "slack", status: "active" } as never],
  viewer: { userId: "me", role: "owner" },
  names: { ann: "Ann Lee" },
  now: NOW,
  ...over,
});
type Props = ComponentProps<typeof ApprovalsView>;
const render = (data: Partial<Inbox> = {}, over: Partial<Props> = {}) =>
  renderToStaticMarkup(
    createElement(ApprovalsView, {
      tenantId: "T",
      data: { state: "ok", data: inbox(data) },
      busy: false,
      notice: null,
      onDecide: () => {},
      onScreen: async () => new Blob(),
      ...over,
    }),
  ).replaceAll("<!-- -->", "");

describe("approval inbox", () => {
  it("shows the exact payload, the task, the account and the decision buttons to an owner", () => {
    const html = render();
    expect(html).toContain("EXACT-PAYLOAD");
    expect(html).toContain("Support wants to use slack.post_message");
    expect(html).toContain("Waiting for a decision");
    expect(html).toContain('href="/app/T/tasks/t1"');
    expect(html).toContain("Tell the team");
    expect(html).toContain("Team chat (slack)");
    expect(html).toContain(">Approve</button>");
    expect(html).toContain(">Reject</button>");
    expect(html).toContain("cannot be edited");
  });

  it("shows a click or a text in words and keeps Approve locked until the screen is shown", () => {
    const bound = { session: "s", screen: { sha256: "HASH", width: 1024, height: 768 } };
    const click = render({
      pending: [approval({ tool_id: "computer.click", payload: { x: 5, y: 6, ...bound } })],
    });
    expect(click).toContain("Support wants to click on its screen");
    expect(click).toContain("Click once at 5, 6");
    expect(click).toContain("Show the screen");
    expect(click).toMatch(/disabled=""[^>]*>Approve</);
    expect(click).not.toContain("HASH");
    const type = render({
      pending: [approval({ tool_id: "computer.type", payload: { text: "TYPE-THIS", ...bound } })],
    });
    expect(type).toContain("TYPE-THIS");
    const member = render({
      viewer: { userId: "me", role: "member" },
      pending: [approval({ tool_id: "computer.click", payload: { x: 5, y: 6, ...bound } })],
    });
    expect(member).not.toContain("</button>");
  });

  it("offers a member, the requester and an expired request no decision", () => {
    for (const html of [
      render({ viewer: { userId: "me", role: "member" } }),
      render({ viewer: { userId: "service", role: "owner" } }),
      render({ pending: [approval({ expires_at: "2026-12-05T11:59:00Z" })] }),
    ])
      expect(html).not.toContain("</button>");
    expect(render({ pending: [approval({ expires_at: "2026-12-05T11:59:00Z" })] })).toContain(
      "Expired — nothing ran",
    );
  });

  it("shows an email from chat as text, with its decision buttons", () => {
    const payload = {
      to: ["jane@x.example"],
      subject: "Plan",
      text: "Line 1\nLine 2",
      inbox_id: "i",
    };
    const html = render({
      pending: [approval({ tool_id: "agentidentity.send_message", payload })],
    });
    expect(html).toContain("Email from Support: Plan");
    expect(html).toContain("To: jane@x.example\nSubject: Plan\n\nLine 1\nLine 2");
    expect(html).toContain(">Approve</button>");
    const extra = render({
      pending: [
        approval({ tool_id: "agentidentity.send_message", payload: { ...payload, bcc: "HIDDEN" } }),
      ],
    });
    expect(extra).toContain("HIDDEN");
  });

  it("sends an email to its review page instead of deciding it here", () => {
    const html = render({
      replies: [
        { id: "r1", approval_id: "a1", subject: "Hello", recipient: "x@y.example" } as never,
      ],
    });
    expect(html).toContain('href="/app/T/replies/r1"');
    expect(html).toContain("Review or edit the message to x@y.example");
    expect(html).not.toContain("</button>");
  });

  it("does not offer a member editing", () => {
    const html = render({
      viewer: { userId: "me", role: "member" },
      replies: [
        { id: "r1", approval_id: "a1", subject: "Hello", recipient: "x@y.example" } as never,
      ],
    });
    expect(html).toContain("View the message to x@y.example");
    expect(html).not.toContain("edit");
  });

  it("lists approved, rejected and expired outcomes with who decided", () => {
    const at = "2026-12-05T11:30:00Z";
    const html = render({
      pending: [],
      recent: [
        approval({ id: "1", status: "approved", decided_by: "me", decided_at: at }),
        approval({
          id: "2",
          status: "rejected",
          decided_by: "other",
          decided_at: at,
          decision_reason: "wrong channel",
        }),
        approval({ id: "3", status: "expired" }),
        approval({ id: "4", status: "consumed", decided_by: "me", decided_at: at }),
        approval({ id: "5", status: "approved", decided_by: "ann", decided_at: at }),
      ],
    });
    for (const text of [
      "Approved — not run yet",
      "Rejected — nothing ran",
      "Expired — nothing ran",
      "Approved and used once",
      "by you",
      "by another owner",
      "by Ann Lee",
      "wrong channel",
      "Nothing is waiting for approval.",
    ])
      expect(html).toContain(text);
  });

  it("has loading, error, success and empty states", () => {
    expect(render({}, { data: { state: "loading" } })).toContain("Loading…");
    const failed = render({}, { data: { state: "error", message: "Could not load." } });
    expect(failed).toContain("Could not load.");
    expect(failed).not.toContain("Nothing is waiting");
    expect(render({}, { notice: { kind: "error", text: "Already decided." } })).toContain(
      'role="alert"',
    );
    expect(render({}, { notice: { kind: "ok", text: "Rejected." } })).toContain('role="status"');
    expect(render({ pending: [] })).toContain("No decisions yet.");
    expect(render({}, { busy: true })).toContain('disabled=""');
  });
});

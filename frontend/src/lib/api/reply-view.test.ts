import { describe, expect, it } from "vitest";

import {
  canDecide,
  canResolve,
  canRevise,
  decisionNote,
  noun,
  offered,
  listState,
  STATE_TEXT,
  type ReplyReview,
} from "./reply-view";

function review(over: Partial<ReplyReview> = {}): ReplyReview {
  return {
    proposal: {
      id: "r1",
      agent_id: "a1",
      channel_id: "c1",
      event_id: "e1",
      origin_task_id: "t1",
      send_task_id: "t2",
      approval_id: "p1",
      recipient: "jane@example.com",
      subject: "Re: Hello",
      body: "Hi Jane",
      inbox_address: "research-agent@agent-identity.dev",
      inbox_external_id: "idn_1",
      payload_digest: "a".repeat(64),
      blocked_reason: null,
      status: "pending",
      reviewer_id: null,
      decided_at: null,
      decision_reason: null,
      error_code: null,
      message_id: null,
      sent_at: null,
      created_at: "",
      updated_at: "",
    },
    inbound: {
      sender: "Jane <jane@example.com>",
      subject: "Hello",
      text: "Please call me",
      thread_id: "th1",
      message_id: "m1",
      received_at: "",
    },
    version: "aaaaaaaaaaaa",
    state: "PENDING_REVIEW",
    thread_changed: false,
    expires_at: "2026-12-01T00:00:00Z",
    superseded_by: null,
    previous_id: null,
    reconcile_hint: null,
    ...over,
  };
}

describe("deciding on a reply", () => {
  it("lets a person decide only on a pending message that nothing has overtaken", () => {
    expect(canDecide(review())).toBe(true);
    expect(canDecide(review({ state: "BLOCKED" }))).toBe(false);
    expect(canDecide(review({ state: "SENT" }))).toBe(false);
    expect(canDecide(review({ state: "SEND_UNCERTAIN" }))).toBe(false);
    expect(canDecide(review({ state: "EXPIRED" }))).toBe(false);
    expect(canDecide(review({ thread_changed: true }))).toBe(false);
  });

  it("never offers approval without the digest the person was shown", () => {
    const r = review();
    expect(canDecide({ ...r, proposal: { ...r.proposal, payload_digest: null } })).toBe(false);
  });

  it("says plainly why a message cannot be approved", () => {
    expect(decisionNote(review())).toBeNull();
    expect(decisionNote(review({ thread_changed: true }))).toMatch(/newer message/i);
    expect(decisionNote(review({ state: "BLOCKED" }))).toMatch(/cannot be sent/i);
    expect(decisionNote(review({ state: "EXPIRED" }))).toMatch(/24 hours/i);
    expect(decisionNote(review({ state: "SEND_UNCERTAIN" }))).toMatch(/Sent folder/i);
  });

  it("names every state in words a customer reads", () => {
    for (const state of Object.keys(STATE_TEXT))
      expect(STATE_TEXT[state as ReplyReview["state"]]).toBeTruthy();
    expect(STATE_TEXT.SENT).toMatch(/accepted/i);
  });
});

describe("revising and resolving", () => {
  it("offers an edit while a message waits, is approved unsent, or its approval lapsed", () => {
    expect(canRevise(review())).toBe(true);
    expect(canRevise(review({ state: "EXPIRED" }))).toBe(true);
    expect(canRevise(review({ state: "APPROVED" }))).toBe(true);
    for (const state of [
      "SENT",
      "SENDING",
      "REJECTED",
      "SEND_UNCERTAIN",
      "BLOCKED",
      "FAILED",
    ] as const)
      expect(canRevise(review({ state }))).toBe(false);
    expect(canRevise(review({ superseded_by: "r2" }))).toBe(false);
  });

  it("lets a person resolve only an uncertain send, and never calls acceptance delivery", () => {
    expect(canResolve(review({ state: "SEND_UNCERTAIN" }))).toBe(true);
    expect(canResolve(review({ state: "SENT" }))).toBe(false);
    expect(STATE_TEXT.SENT.toLowerCase()).not.toContain("delivered");
    expect(STATE_TEXT.SENT.toLowerCase()).toContain("accepted");
    expect(decisionNote(review({ state: "SUPERSEDED" }))).toContain("newer");
  });
});

describe("the list shows a plain state, not the raw status", () => {
  const base = review().proposal;
  const row = (over: Partial<typeof base>) => ({ ...base, ...over });

  it("marks a version replaced by a newer one as superseded, whatever its raw status", () => {
    const old = row({ id: "r1", status: "pending", send_task_id: "s1" });
    const next = row({ id: "r2", origin_task_id: "s1", send_task_id: "s2" });
    expect(listState(old, [old, next])).toBe(STATE_TEXT.SUPERSEDED);
    expect(listState(next, [old, next])).toBe("Waiting for your decision");
    expect(listState(row({ status: "approved", send_task_id: "s1" }), [old, next])).toBe(
      STATE_TEXT.SUPERSEDED,
    );
  });

  it("words the other states and never calls provider acceptance delivery", () => {
    const only = (p: ReturnType<typeof row>) => listState(p, [p]);
    expect(only(row({ status: "sent" }))).toBe(STATE_TEXT.SENT);
    expect(only(row({ status: "failed", error_code: "outcome_unknown" }))).toBe(
      STATE_TEXT.SEND_UNCERTAIN,
    );
    expect(only(row({ status: "failed", error_code: "approval_expired" }))).toBe(
      STATE_TEXT.EXPIRED,
    );
    expect(only(row({ status: "pending", blocked_reason: "send_not_permitted" }))).toBe(
      STATE_TEXT.BLOCKED,
    );
    expect(only(row({ status: "rejected" }))).toContain("nothing was sent");
    expect(only(row({ status: "sent" })).toLowerCase()).not.toContain("delivered");
  });
});

describe("wording by channel kind", () => {
  it("calls only email an email; chat (Slack included) and phone are messages", () => {
    expect(noun(review())).toBe("email"); // a response without a kind is an email
    expect(noun(review({ kind: "email" }))).toBe("email");
    expect(noun(review({ kind: "chat" }))).toBe("message");
    expect(noun(review({ kind: "phone" }))).toBe("message");
  });

  it("never mentions a mailbox for a blocked chat or phone reply", () => {
    expect(decisionNote(review({ state: "BLOCKED", kind: "email" }))).toMatch(/mailbox/);
    for (const kind of ["chat", "phone"] as const) {
      const note = decisionNote(review({ state: "BLOCKED", kind }));
      expect(note).toMatch(/channel/);
      expect(note).not.toMatch(/mailbox|email/i);
    }
  });

  it("claims only that the provider accepted a send, whatever the kind", () => {
    expect(STATE_TEXT.SENT).toBe("Accepted by the provider");
  });
});

describe("who is offered the buttons", () => {
  it("offers an owner what the state allows, with no note", () => {
    const r = review({ state: "PENDING_REVIEW" });
    expect(offered(r, "owner")).toEqual({
      decide: true,
      revise: true,
      resolve: false,
      ownerOnly: null,
    });
  });

  it("offers nobody else a button, and says why when there was something to do", () => {
    for (const role of ["member", "viewer", null])
      for (const state of ["PENDING_REVIEW", "SEND_UNCERTAIN"] as const) {
        const o = offered(review({ state }), role);
        expect([o.decide, o.revise, o.resolve]).toEqual([false, false, false]);
        expect(o.ownerOnly).toContain("Only a workspace owner");
      }
    expect(offered(review({ state: "SENT" }), "member").ownerOnly).toBeNull();
  });
});

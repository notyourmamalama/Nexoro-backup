import { describe, expect, it } from "vitest";

import { approvalGate } from "./approval-view";
import type { Approval } from "./tasks";

const approval = (over: Partial<Approval> = {}) =>
  ({
    status: "pending",
    tool_id: "gmail.create_draft",
    requested_by: "worker",
    expires_at: "2030-01-01T00:00:00Z",
    ...over,
  }) as Approval;
const owner = { userId: "me", role: "owner" } as const;
const now = Date.parse("2026-01-01T00:00:00Z");

describe("approvalGate", () => {
  it("lets an owner decide a live request made by someone else", () => {
    expect(approvalGate(approval(), owner, now)).toEqual({
      approve: true,
      reject: true,
      note: null,
    });
  });

  it("offers no decision when expired, decided, not an owner, or self-requested", () => {
    const blocked = [
      approvalGate(approval({ expires_at: "2025-01-01T00:00:00Z" }), owner, now),
      approvalGate(approval({ status: "approved" }), owner, now),
      approvalGate(approval(), { userId: "me", role: "member" }, now),
      approvalGate(approval(), { userId: "me", role: null }, now),
      approvalGate(approval({ requested_by: "me" }), owner, now),
    ];
    for (const gate of blocked) {
      expect(gate.approve || gate.reject).toBe(false);
      expect(gate.note).toBeTruthy();
    }
  });

  it("never approves a computer action blind, but allows rejecting it", () => {
    const gate = approvalGate(approval({ tool_id: "computer.click" }), owner, now);
    expect(gate).toMatchObject({ approve: false, reject: true });
  });
});

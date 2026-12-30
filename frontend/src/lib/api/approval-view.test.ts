import { describe, expect, it } from "vitest";

import { approvalGate, computerAction, screenProblem } from "./approval-view";
import { ApiError } from "./client";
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

  const payload = { x: 511, y: 0, session: "s", screen: { sha256: "h", width: 1024, height: 768 } };
  const waiting = (over: Record<string, unknown> = {}, tool_id = "computer.click") =>
    approval({ tool_id, payload: { ...payload, ...over } });

  it("approves a computer action only while its screen is shown and its payload is understood", () => {
    expect(approvalGate(waiting(), owner, now).approve).toBe(false);
    expect(approvalGate(waiting(), owner, now, true)).toMatchObject({ approve: true, note: null });
    for (const odd of [waiting({ button: "right" }), waiting({}, "computer.drag")])
      expect(approvalGate(odd, owner, now, true).approve).toBe(false);
    expect(approvalGate(waiting(), { userId: "me", role: "member" }, now, true).approve).toBe(
      false,
    );
  });

  it("puts the marker on the middle of the pixel that will be clicked", () => {
    expect(computerAction(waiting())).toMatchObject({ left: 49.951171875 });
    expect(computerAction(waiting({ y: 767 }))).toMatchObject({ top: (767.5 / 768) * 100 });
  });

  it("says why there is no picture", () => {
    const said = ["screen_changed", "session_lost", "too_soon", "screen_unavailable"].map((c) =>
      screenProblem(new ApiError(409, "x", c)),
    );
    expect(new Set(said).size).toBe(4);
    expect(screenProblem(new Error())).toBe(said[3]);
  });
});

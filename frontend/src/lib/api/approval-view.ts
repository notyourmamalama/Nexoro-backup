/** Who may decide a pending approval from the inbox, and why not. Pure, so it is easy to test.
 * The server enforces all of this again: these rules only decide which buttons are offered. */

import type { Membership } from "@/lib/api/nexoro";
import type { Approval } from "@/lib/api/tasks";

import { ApiError } from "./client"; // relative: the unit tests resolve no aliases

export type Gate = { approve: boolean; reject: boolean; note: string | null };

/** `screenShown`: the screen a click or text applies to is on the page right now. */
export function approvalGate(
  a: Approval,
  viewer: { userId: string; role: Membership["role"] | null },
  now: number,
  screenShown = false,
): Gate {
  const none = (note: string): Gate => ({ approve: false, reject: false, note });
  if (a.status !== "pending") return none("This has already been decided.");
  if (Date.parse(a.expires_at) <= now) return none("This request has expired. Nothing will run.");
  if (viewer.role !== "owner") return none("Only a workspace owner can decide this.");
  if (a.requested_by === viewer.userId) return none("You cannot approve your own request.");
  if (a.tool_id.startsWith("computer.") && !(screenShown && computerAction(a)))
    return { approve: false, reject: true, note: "Look at the screen before you approve." };
  return { approve: true, reject: true, note: null };
}

/** `left` and `top` are where the click lands, in percent of the picture. */
export type ComputerAction =
  | { kind: "click"; x: number; y: number; left: number; top: number }
  | { kind: "type"; text: string };

/** A click or a text in words the person can check; null when the payload is anything else. */
export function computerAction(a: Approval): ComputerAction | null {
  const { session, screen, ...input } = a.payload;
  const { width, height } = (screen ?? {}) as { width?: unknown; height?: unknown };
  if (typeof session !== "string" || typeof width !== "number" || typeof height !== "number")
    return null;
  const fields = Object.keys(input).sort().join();
  const { x, y, text } = input;
  if (
    a.tool_id === "computer.click" &&
    fields === "x,y" &&
    typeof x === "number" &&
    typeof y === "number"
  )
    return {
      kind: "click",
      x,
      y,
      left: ((x + 0.5) / width) * 100,
      top: ((y + 0.5) / height) * 100,
    };
  if (a.tool_id === "computer.type" && fields === "text" && typeof text === "string")
    return { kind: "type", text };
  return null;
}

/** Why there is no picture. */
export function screenProblem(e: unknown): string {
  switch (e instanceof ApiError ? e.code : null) {
    case "screen_changed":
      return "The screen has changed since the agent asked, so this cannot be approved as it is. Look again in a moment, or reject it.";
    case "session_lost":
      return "The agent's screen is gone, so this can no longer run. Reject it and ask again.";
    case "too_soon":
      return "Wait two seconds, then look again.";
    default:
      return "The screen cannot be shown right now, so this cannot be approved.";
  }
}

/** Where one approval stands, in words. A pending one past its time is expired even before the server says so. */
export function decisionState(a: Approval, now: number): string {
  if (a.status === "pending")
    return Date.parse(a.expires_at) <= now ? "Expired — nothing ran" : "Waiting for a decision";
  return {
    approved: "Approved — not run yet",
    consumed: "Approved and used once",
    rejected: "Rejected — nothing ran",
    expired: "Expired — nothing ran",
    revoked: "Withdrawn — it can no longer run",
  }[a.status];
}

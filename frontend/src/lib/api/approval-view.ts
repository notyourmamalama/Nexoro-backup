/** Who may decide a pending approval from the inbox, and why not. Pure, so it is easy to test.
 * The server enforces all of this again: these rules only decide which buttons are offered. */

import type { Membership } from "@/lib/api/nexoro";
import type { Approval } from "@/lib/api/tasks";

export type Gate = { approve: boolean; reject: boolean; note: string | null };

export function approvalGate(
  a: Approval,
  viewer: { userId: string; role: Membership["role"] | null },
  now: number,
): Gate {
  const none = (note: string): Gate => ({ approve: false, reject: false, note });
  if (a.status !== "pending") return none("This has already been decided.");
  if (Date.parse(a.expires_at) <= now) return none("This request has expired. Nothing will run.");
  if (viewer.role !== "owner") return none("Only a workspace owner can decide this.");
  if (a.requested_by === viewer.userId) return none("You cannot approve your own request.");
  if (a.tool_id.startsWith("computer."))
    return {
      approve: false,
      reject: true,
      note: "The screen this acts on cannot be shown here yet, so it cannot be approved.",
    };
  return { approve: true, reject: true, note: null };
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

/** The review model and the pure rules for deciding on a proposed email (no network, easy to test). */

export type ReplyStatus = "pending" | "approved" | "rejected" | "sent" | "failed";
export type ReplyState =
  | "PENDING_REVIEW"
  | "BLOCKED"
  | "APPROVED"
  | "SENDING"
  | "SENT"
  | "SEND_UNCERTAIN"
  | "REJECTED"
  | "EXPIRED"
  | "SUPERSEDED"
  | "FAILED";

export type ReplyProposal = {
  id: string;
  agent_id: string;
  channel_id: string;
  event_id: string;
  origin_task_id: string;
  send_task_id: string | null;
  approval_id: string | null;
  recipient: string;
  subject: string;
  body: string;
  inbox_address: string;
  inbox_external_id: string;
  payload_digest: string | null;
  blocked_reason: string | null;
  status: ReplyStatus;
  reviewer_id: string | null;
  decided_at: string | null;
  decision_reason: string | null;
  error_code: string | null;
  message_id: string | null;
  sent_at: string | null;
  created_at: string;
  updated_at: string;
};
export type InboundView = {
  sender: string;
  subject: string;
  text: string;
  thread_id: string;
  message_id: string;
  received_at: string;
};
export type ReplyReview = {
  proposal: ReplyProposal;
  inbound: InboundView;
  version: string;
  kind?: "email" | "chat" | "phone";
  state: ReplyState;
  thread_changed: boolean;
  expires_at: string | null;
  superseded_by: string | null;
  previous_id: string | null;
  reconcile_hint: string | null;
};

/** What the customer reads for each state. */
export const STATE_TEXT: Record<ReplyState, string> = {
  PENDING_REVIEW: "Waiting for your decision",
  BLOCKED: "Cannot be sent as things stand",
  APPROVED: "Approved: it will be sent",
  SENDING: "Sending…",
  SENT: "Accepted by the provider",
  SEND_UNCERTAIN: "Not sure whether the provider accepted it",
  REJECTED: "Rejected: nothing was sent",
  EXPIRED: "The approval expired: nothing was sent",
  SUPERSEDED: "Replaced by a newer version: nothing was sent",
  FAILED: "Could not be sent",
};

/** What to call the thing being reviewed: only email has a mailbox, a subject and a Sent folder. */
export const noun = (r: ReplyReview): "email" | "message" =>
  (r.kind ?? "email") === "email" ? "email" : "message";

/** A person may decide only on a pending message with a content hash that nothing has overtaken. */
export const canDecide = (r: ReplyReview): boolean =>
  r.state === "PENDING_REVIEW" && !r.thread_changed && r.proposal.payload_digest !== null;

/** Why the decision buttons are not offered, in plain words (null when they are). */
export function decisionNote(r: ReplyReview): string | null {
  if (r.thread_changed)
    return "A newer message arrived in this conversation. Look at the thread again before sending anything.";
  if (r.state === "BLOCKED")
    return `This message cannot be sent as things stand (sending may be switched off for this ${noun(r) === "email" ? "mailbox" : "channel"}).`;
  if (r.state === "EXPIRED")
    return "The approval lasted 24 hours and has expired. Nothing was sent.";
  if (r.state === "SUPERSEDED")
    return "This version was replaced by a newer one. Only the newer version can be approved.";
  if (r.state === "SEND_UNCERTAIN")
    return (
      r.reconcile_hint ??
      "The provider may already have accepted it. Check the mailbox's Sent folder; Nexoro will never resend it by itself."
    );
  return null;
}

/** An owner may edit (or renew) a message that is waiting, approved but not yet sent, or whose approval lapsed. */
export const canRevise = (r: ReplyReview): boolean =>
  (r.state === "PENDING_REVIEW" || r.state === "APPROVED" || r.state === "EXPIRED") &&
  r.superseded_by === null &&
  r.proposal.payload_digest !== null;

/** Only a send of unknown outcome can be resolved by hand, and only the owner's check of the Sent folder counts. */
export const canResolve = (r: ReplyReview): boolean => r.state === "SEND_UNCERTAIN";

/** What this viewer is offered. Only a workspace owner decides, edits or resolves: the API refuses everyone
 * else, so they are told instead of being shown buttons. */
export function offered(r: ReplyReview, role: string | null) {
  const owner = role === "owner";
  const decide = canDecide(r);
  const revise = canRevise(r);
  const resolve = canResolve(r);
  return {
    decide: owner && decide,
    revise: owner && revise,
    resolve: owner && resolve,
    ownerOnly:
      !owner && (decide || revise || resolve)
        ? "Only a workspace owner can decide or edit this."
        : null,
  };
}

const LIST_TEXT: Record<ReplyStatus, string> = {
  pending: "Waiting for your decision",
  approved: "Approved: it will be sent",
  rejected: "Rejected: nothing was sent",
  sent: "Accepted by the provider",
  failed: "Could not be sent",
};

/** The plain state of one row in the list. A row is superseded when another row was made from its send task
 * (the same rule the detail view applies); otherwise its status in words, never the raw code. */
export function listState(item: ReplyProposal, all: ReplyProposal[]): string {
  if (item.send_task_id !== null && all.some((o) => o.origin_task_id === item.send_task_id))
    return STATE_TEXT.SUPERSEDED;
  if (item.status === "pending" && item.blocked_reason) return STATE_TEXT.BLOCKED;
  if (item.status === "failed" && item.error_code === "outcome_unknown")
    return STATE_TEXT.SEND_UNCERTAIN;
  if (item.status === "failed" && item.error_code === "approval_expired") return STATE_TEXT.EXPIRED;
  return LIST_TEXT[item.status];
}

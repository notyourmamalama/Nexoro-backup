/** Typed calls for reviewing and approving a proposed email: the exact message, what it answers, the decision. */

import { apiFetch } from "@/lib/api/client";
import type { ReplyProposal, ReplyReview, ReplyStatus } from "@/lib/api/reply-view";

const base = (t: string) => `/api/v1/client/tenants/${encodeURIComponent(t)}/replies`;

export const listReplies = (t: string, status?: ReplyStatus) =>
  apiFetch<ReplyProposal[]>(`${base(t)}?limit=200${status ? `&status=${status}` : ""}`);
export const getReview = (t: string, id: string) =>
  apiFetch<ReplyReview>(`${base(t)}/${id}/review`);
/** Approves THIS exact message: the digest is the one the person was shown. */
export const approveReply = (t: string, id: string, payloadDigest: string) =>
  apiFetch<ReplyProposal>(`${base(t)}/${id}/approve`, {
    method: "POST",
    body: { payload_digest: payloadDigest },
  });
export const rejectReply = (t: string, id: string, reason: string | null) =>
  apiFetch<ReplyProposal>(`${base(t)}/${id}/reject`, { method: "POST", body: { reason } });
/** Edits (or, with no edit, renews a lapsed approval of) a message: a NEW version that must be approved again. */
export const reviseReply = (t: string, id: string, edit: { subject?: string; body?: string }) =>
  apiFetch<ReplyProposal>(`${base(t)}/${id}/revise`, { method: "POST", body: edit });
/** Records what the owner found in the mailbox's Sent folder for a send of unknown outcome. */
export const resolveReply = (t: string, id: string, delivered: boolean, note: string | null) =>
  apiFetch<ReplyProposal>(`${base(t)}/${id}/resolve`, {
    method: "POST",
    body: { delivered, note },
  });

/** Owner-only calls for drafts whose outcome is unknown. Looking and recording never create or send anything. */

import { apiFetch } from "@/lib/api/client";
import type { DraftOutcome, UnresolvedDraft } from "@/lib/api/draft-view";

const base = (t: string) => `/api/v1/client/tenants/${encodeURIComponent(t)}`;

export const listUnresolvedDrafts = (t: string) =>
  apiFetch<UnresolvedDraft[]>(`${base(t)}/drafts-unresolved`);
/** One read-only look at the mailbox. */
export const lookupDraft = (t: string, eventId: string) =>
  apiFetch<DraftOutcome>(`${base(t)}/drafts/${eventId}/lookup`, { method: "POST" });
/** Records the draft the person was shown; the server looks again before it does. */
export const confirmDraft = (t: string, eventId: string, providerDraftId: string) =>
  apiFetch<DraftOutcome>(`${base(t)}/drafts/${eventId}/confirm`, {
    method: "POST",
    body: { provider_draft_id: providerDraftId },
  });

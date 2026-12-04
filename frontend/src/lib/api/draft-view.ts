/** Plain wording for a draft whose outcome is unknown, and what the owner may do with a mailbox check. */

export type UnresolvedDraft = {
  event_id: string;
  task_id: string;
  agent_id: string;
  channel_id: string;
  connection_id: string;
  mailbox: string;
  sender: string;
  subject: string;
  thread_id: string;
  state: "creating" | "uncertain";
  error_code: string | null;
  created_at: string;
  updated_at: string;
};

export type DraftOutcome = {
  outcome: "candidate" | "recorded" | "already_recorded" | "not_found" | "ambiguous" | "refused";
  provider_draft_id: string | null;
  reason: string | null;
};

const REFUSALS: Record<string, string> = {
  task_still_running: "The attempt may still be running. Try again after it has ended.",
  not_unresolved: "This draft no longer needs a decision.",
  no_evidence_of_an_attempt: "There is no record of an attempt to match a draft against.",
  provider_lookup_failed: "The mailbox could not be checked. Nothing was changed.",
  draft_already_assigned: "That draft is already recorded for another email.",
};

export function outcomeText(o: DraftOutcome): string {
  switch (o.outcome) {
    case "candidate":
      return `One matching unsent draft was found (${o.provider_draft_id}). Nothing is recorded until you record it.`;
    case "recorded":
      return "The draft is now recorded for this email. Nothing was sent.";
    case "already_recorded":
      return "A draft is already recorded for this email.";
    case "not_found":
      return "No matching draft was found. This stays unresolved.";
    case "ambiguous":
      return "Several drafts could be it, so none is chosen. This stays unresolved.";
    case "refused":
      return REFUSALS[o.reason ?? ""] ?? "The mailbox check was refused. Nothing was changed.";
  }
}

/** The id the owner may record: only the one proven candidate. */
export const recordable = (o: DraftOutcome | undefined): string | null =>
  o?.outcome === "candidate" ? o.provider_draft_id : null;

/** After these the row is no longer unresolved. */
export const settled = (o: DraftOutcome): boolean =>
  o.outcome === "recorded" || o.outcome === "already_recorded";

/** What a company tells its agents: documents as text, the facts found in them, and the confirmed facts. */

import { apiBlob, apiFetch } from "./client";

export const MAX_TEXT = 100_000;
/** the most the API lists at once */
export const ROWS = 200;

export type Source = {
  id: string;
  title: string;
  media_type: string;
  status: "ready" | "failed" | "removed";
  version: number;
  created_by: string;
  created_at: string;
  updated_at: string;
};
export type Conflict = {
  kind: "duplicate" | "differs";
  memory_id: string;
  verified: boolean;
  existing: string;
};
export type FoundFact = {
  id: string;
  source_id: string;
  content: string;
  evidence: { quote: string };
  conflicts: Conflict[];
};
export type ConfirmedFact = { id: string; content: string };
export type Hit = {
  section: { id: string; source_id: string; text: string };
  source_title: string;
};
export type Text = { title: string; text: string };

const base = (t: string) => `/api/v1/client/tenants/${encodeURIComponent(t)}`;
const source = (t: string, id: string) => `${base(t)}/knowledge/sources/${encodeURIComponent(id)}`;

export const listSources = (t: string) =>
  apiFetch<Source[]>(`${base(t)}/knowledge/sources?limit=${ROWS}`);
export const getSource = (t: string, id: string) => apiFetch<Source>(source(t, id));
export const getSourceContent = (t: string, id: string) => apiBlob(`${source(t, id)}/content`);
export const addText = (t: string, body: Text) =>
  apiFetch<Source>(`${base(t)}/knowledge/texts`, { method: "POST", body });
export const replaceText = (t: string, id: string, body: Text & { version: number }) =>
  apiFetch<Source>(`${base(t)}/knowledge/texts/${encodeURIComponent(id)}`, { method: "PUT", body });
export const removeSource = (t: string, id: string) =>
  apiFetch<Source>(source(t, id), { method: "DELETE" });
export const findAgain = (t: string, id: string) =>
  apiFetch<unknown>(`${source(t, id)}/extract`, { method: "POST" });
export const searchKnowledge = (t: string, words: string) =>
  apiFetch<Hit[]>(`${base(t)}/knowledge/search?q=${encodeURIComponent(words)}`);
/** Of one document, or of all of them. */
export const listFound = async (t: string, id?: string) =>
  (
    await apiFetch<FoundFact[]>(
      `${base(t)}/knowledge/proposals?status=pending&limit=${ROWS}${id ? `&source_id=${encodeURIComponent(id)}` : ""}`,
    )
  ).filter((fact) => !alreadyKnown(fact));
export const confirmFact = (t: string, id: string, replaces: string | null = null) =>
  apiFetch<unknown>(`${base(t)}/knowledge/proposals/${id}/approve`, {
    method: "POST",
    body: { replaces },
  });
export const rejectFact = (t: string, id: string) =>
  apiFetch<unknown>(`${base(t)}/knowledge/proposals/${id}/reject`, { method: "POST" });
export const listConfirmed = (t: string, id: string) =>
  apiFetch<ConfirmedFact[]>(
    `${base(t)}/memories?status=active&limit=${ROWS}&document=${encodeURIComponent(id)}`,
  );
export const stopUsing = (t: string, memory: string) =>
  apiFetch<unknown>(`${base(t)}/memories/${memory}/archive`, { method: "POST" });

/** Nobody has to confirm the same fact twice, for example after an edit that left it as it was. */
const alreadyKnown = (fact: FoundFact) =>
  fact.conflicts.some((c) => c.kind === "duplicate" && c.verified);
/** The confirmed fact that says something else: a person must choose between the two. */
export const confirmedOther = (fact: FoundFact): Conflict | null =>
  fact.conflicts.find((c) => c.kind === "differs" && c.verified) ?? null;

export const waitingCounts = (facts: FoundFact[]): Map<string, number> => {
  const counts = new Map<string, number>();
  for (const f of facts) counts.set(f.source_id, (counts.get(f.source_id) ?? 0) + 1);
  return counts;
};

/** The line of a found part that has the words, for the list of results. */
export function matchingLine(text: string, words: string): string {
  const wanted = words.toLowerCase().split(/\s+/).filter(Boolean);
  const lines = text.split("\n").filter((line) => line.trim());
  const count = (line: string) => wanted.filter((w) => line.toLowerCase().includes(w)).length;
  const best = lines.reduce((a, b) => (count(b) > count(a) ? b : a), lines[0] ?? "");
  return best.length > 200 ? `${best.slice(0, 200)}…` : best;
}

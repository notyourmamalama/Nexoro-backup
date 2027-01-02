/** The notes agents work with: short facts a person confirmed, wrote or stopped. */

import { apiBlob, ApiError, apiFetch } from "./client"; // relative: the unit tests resolve no aliases

export const NOTE_PAGE = 50;
/** an agent is given no more than this of one note */
export const MAX_NOTE = 500;

export type Note = {
  id: string;
  subject_ref: string | null;
  content: string;
  source_kind: "user_stated" | "imported" | "conversation" | "agent_inferred";
  source_ref: string | null;
  verification: "verified" | "unverified";
  created_at: string;
  expires_at: string | null;
  status: "active" | "archived";
  archived_at: string | null;
  archived_reason: string | null;
};

const base = (t: string) => `/api/v1/client/tenants/${encodeURIComponent(t)}/memories`;

/** The newest first. `after` is the last note already shown. */
export function listNotes(
  t: string,
  { q = "", stopped = false, after }: { q?: string; stopped?: boolean; after?: Note } = {},
): Promise<Note[]> {
  const params = new URLSearchParams({
    status: stopped ? "archived" : "active",
    limit: String(NOTE_PAGE),
  });
  if (q) params.set("q", q);
  if (after) {
    params.set("before", after.created_at);
    params.set("before_id", after.id);
  }
  return apiFetch<Note[]>(`${base(t)}?${params}`);
}

async function write(path: string, body: object): Promise<Note> {
  try {
    return await apiFetch<Note>(path, { method: "POST", body });
  } catch (e) {
    if (e instanceof ApiError && e.code === "looks_like_secret")
      throw new Error("This looks like a password or a key. Notes are no safe place for it.");
    throw changed(e);
  }
}
const changed = (e: unknown) =>
  e instanceof ApiError && (e.status === 409 || e.status === 404)
    ? new Error("Somebody else changed this note. Load the page again.")
    : e;

export const addNote = (t: string, content: string) =>
  write(base(t), { category: "business", content, source_kind: "user_stated" });
export const correctNote = (t: string, note: Note, content: string) =>
  write(`${base(t)}/${note.id}/correct`, {
    content,
    source_kind: "user_stated",
    expires_at: note.expires_at,
  });
export const stopNote = (t: string, id: string) =>
  apiFetch<Note>(`${base(t)}/${id}/archive`, { method: "POST" }).catch((e: unknown) => {
    throw changed(e);
  });
/** 204 has no JSON body, so this uses the raw call. */
export const deleteNote = (t: string, id: string) =>
  apiBlob(`${base(t)}/${id}`, { method: "DELETE" }).then(
    () => {},
    (e: unknown) => {
      if (e instanceof ApiError && e.status === 409)
        throw new Error(
          "A document’s confirmed fact belongs to this note, so it stays here. No agent uses it.",
        );
      throw changed(e);
    },
  );

/** The document a note was found in. */
export const noteDocument = (n: Note): string | null =>
  /^knowledge:([0-9a-f-]{36}):v/.exec(n.source_ref ?? "")?.[1] ?? null;
/** Where a note that is not from a document came from. */
export const noteOrigin = (n: Note): string =>
  n.source_kind === "user_stated"
    ? "Added by hand"
    : n.source_kind === "imported"
      ? "Imported"
      : n.verification === "unverified"
        ? "From a task, not confirmed"
        : "From a task";

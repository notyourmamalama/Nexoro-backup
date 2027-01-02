/** The people of a workspace. Only an owner may read or change them. */

import { ApiError, apiBlob, apiFetch } from "./client";

export type Role = "owner" | "member" | "viewer";
export type Person = {
  user_id: string;
  role: Role;
  email: string | null;
  state: "active" | "invited" | null;
};
export type HistoryRow = {
  user_id: string;
  email: string | null;
  action: "invited" | "added" | "role_changed" | "removed";
  role: Role | null;
  by: string;
  by_email: string | null;
  at: string;
};
export type People = { people: Person[]; history: HistoryRow[]; can_invite: boolean };

const base = (t: string) => `/api/v1/client/tenants/${encodeURIComponent(t)}/members`;
const one = (t: string, user: string) => `${base(t)}/${encodeURIComponent(user)}`;

export const listMembers = (t: string) => apiFetch<People>(base(t));
/** `emailed` is false when the address has an account already: nobody tells that person. */
export const inviteMember = (t: string, body: { email: string; role: Role }) =>
  apiFetch<{ user_id: string; emailed: boolean }>(base(t), { method: "POST", body });
export const sendAgain = async (t: string, user: string): Promise<void> => {
  await apiBlob(`${one(t, user)}/resend`, { method: "POST" }); // 204: no JSON body
};
export const changeRole = async (t: string, user: string, role: Role): Promise<void> => {
  await apiBlob(one(t, user), { method: "PUT", body: { role } });
};
export const removeMember = async (t: string, user: string): Promise<void> => {
  await apiBlob(one(t, user), { method: "DELETE" });
};

export const ROLES: Record<Role, string> = {
  owner: "Everything, including approvals, connections and the team",
  member: "Works with agents and tasks, cannot approve",
  viewer: "Can only see the agents",
};

const REFUSALS: Record<string, string> = {
  exists: "This person is already in the workspace.",
  refused: "This account cannot be added. Ask Nexoro for help.",
  address_refused: "No invitation can be sent to this address. Check it for typing mistakes.",
  full: "The workspace is full: 50 people. Remove someone first.",
  limit: "20 invitations were sent in the last 24 hours. Try again tomorrow.",
  last_owner: "A workspace needs at least one owner. Make someone else an owner first.",
  not_signed_in_yet: "This person has to sign in once before they can become an owner.",
  already_active: "This person has already joined, so there is nothing to send.",
};
/** What a refused change means, or null for an error that is not one of ours. */
export const refusal = (error: unknown): string | null =>
  error instanceof ApiError
    ? ((error.code && REFUSALS[error.code]) ??
      (error.status === 422
        ? "Write a complete email address."
        : error.status === 404
          ? "This person is no longer in the workspace."
          : error.status === 502
            ? "The sign-in service did not answer. Please try again later."
            : null))
    : null;

export const personLabel = (email: string | null, user: string): string =>
  email ?? `Account ${user.slice(0, 8)}`;

export function historyText(row: HistoryRow): string {
  const who = personLabel(row.email, row.user_id);
  const what = {
    invited: `sent the invitation to ${who} again`,
    added: `added ${who} as ${row.role}`,
    role_changed: `made ${who} ${row.role === "owner" ? "an" : "a"} ${row.role}`,
    removed: row.by === row.user_id ? "left the workspace" : `removed ${who}`,
  }[row.action];
  return `${personLabel(row.by_email, row.by)} ${what}`;
}

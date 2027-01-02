/** The list of chats, and what a person can do with one. */

import { apiBlob, ApiError, apiFetch } from "./client"; // relative: the unit tests resolve no aliases
import type { Conversation, Message } from "./nexoro";

export const CHAT_PAGE = 50;
const base = (t: string) => `/api/v1/client/tenants/${t}/conversations`;

/** The last used first. `after` is the last chat already shown. */
export function listChats(
  t: string,
  { q = "", after, limit = CHAT_PAGE }: { q?: string; after?: Conversation; limit?: number } = {},
): Promise<Conversation[]> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (q) params.set("q", q);
  if (after?.last_message_at) {
    params.set("before", after.last_message_at);
    params.set("before_id", after.id);
  }
  return apiFetch<Conversation[]>(`${base(t)}?${params}`);
}
export const getChat = (t: string, id: string) => apiFetch<Conversation>(`${base(t)}/${id}`);
export const renameChat = (t: string, id: string, title: string) =>
  apiFetch<Conversation>(`${base(t)}/${id}`, { method: "PATCH", body: { title } });
/** 204 has no JSON body, so this uses the raw call. */
export async function deleteChat(t: string, id: string): Promise<void> {
  try {
    await apiBlob(`${base(t)}/${id}`, { method: "DELETE" });
  } catch (e) {
    if (e instanceof ApiError && e.status === 409)
      throw new Error("An agent is still working on this chat. Wait until it is done, or stop it.");
    if (e instanceof ApiError && e.code === "storage_delete_failed")
      throw new Error("A file of this chat could not be removed, so the chat is still here.");
    throw e;
  }
}

export const chatName = (c: Conversation | null): string => c?.title ?? "Chat without a name";
/** The search matched what was said, not the name: worth saying, or the result looks wrong. */
export const foundInMessages = (c: Conversation, q: string): boolean =>
  q !== "" && !(c.title ?? "").toLowerCase().includes(q.toLowerCase());

/** The newest messages over what is shown: older ones already loaded stay, as long as the two still join up. */
export function joinMessages(held: Message[], newest: Message[]): Message[] {
  const first = newest[0]?.seq;
  const older = held.filter((m) => m.seq < first);
  return older.at(-1)?.seq === first - 1 ? [...older, ...newest] : newest;
}

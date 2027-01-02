import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { chatName, deleteChat, foundInMessages, joinMessages, listChats } from "./chats";
import type { Conversation, Message } from "./nexoro";

vi.mock("../auth/session", () => ({
  validAccessToken: async () => "token",
  clearSession: () => {},
  goToSignIn: () => {},
  goToSecondStep: () => {},
}));

const chat = (title: string | null): Conversation => ({
  id: "c1",
  title,
  agent_id: null,
  message_count: 1,
  created_at: "2027-01-01T00:00:00Z",
  last_message_at: "2027-01-01T10:00:00.123456+00:00",
});
const messages = (from: number, to: number) =>
  Array.from({ length: to - from + 1 }, (_, i) => ({ seq: from + i })) as Message[];
const seqs = (list: Message[]) => list.map((m) => m.seq);

describe("chats", () => {
  const call = vi.fn<typeof fetch>();
  beforeEach(() => vi.stubGlobal("fetch", call));
  afterEach(() => {
    vi.unstubAllGlobals();
    call.mockReset();
  });

  it("asks for the next page after the exact time and id of the last chat", async () => {
    call.mockResolvedValue(new Response("[]"));
    await listChats("t", { q: "50% & more", after: chat("x") });
    const query = new URL(String(call.mock.calls[0][0]), "http://x").searchParams;
    expect(Object.fromEntries(query)).toEqual({
      limit: "50",
      q: "50% & more",
      before: "2027-01-01T10:00:00.123456+00:00",
      before_id: "c1",
    });
  });

  it("says why a chat was not deleted", async () => {
    call.mockResolvedValue(new Response('{"detail":"conflict"}', { status: 409 }));
    await expect(deleteChat("t", "c1")).rejects.toThrow("still working");
    call.mockResolvedValue(new Response('{"detail":"storage_delete_failed"}', { status: 503 }));
    await expect(deleteChat("t", "c1")).rejects.toThrow("still here");
    call.mockResolvedValue(new Response(null, { status: 204 }));
    await expect(deleteChat("t", "c1")).resolves.toBeUndefined();
  });

  it("names a chat and says when only a message matched", () => {
    expect(chatName(chat(null))).toBe("Chat without a name");
    expect(foundInMessages(chat("Price list"), "PRICE")).toBe(false);
    expect(foundInMessages(chat("Hours"), "sunday")).toBe(true);
    expect(foundInMessages(chat(null), "")).toBe(false);
  });

  it("keeps older messages over a re-read, and never leaves a gap", () => {
    expect(seqs(joinMessages(messages(1, 60), messages(12, 61)))).toEqual(seqs(messages(1, 61)));
    expect(seqs(joinMessages(messages(1, 5), messages(10, 59)))).toEqual(seqs(messages(10, 59)));
    expect(seqs(joinMessages([], messages(1, 2)))).toEqual([1, 2]);
    expect(joinMessages([], [])).toEqual([]);
  });
});

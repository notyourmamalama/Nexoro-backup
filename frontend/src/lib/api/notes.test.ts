import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  addNote,
  correctNote,
  deleteNote,
  listNotes,
  noteDocument,
  noteOrigin,
  type Note,
} from "./notes";

vi.mock("../auth/session", () => ({
  validAccessToken: async () => "token",
  clearSession: () => {},
  goToSignIn: () => {},
  goToSecondStep: () => {},
}));

const DOC = "0980e9ee-c80d-58a4-9e12-7d183223270c";
const note = (changes: Partial<Note> = {}): Note => ({
  id: "n1",
  subject_ref: null,
  content: "Closed on 24 December",
  source_kind: "user_stated",
  source_ref: null,
  verification: "verified",
  created_at: "2027-01-01T10:00:00.123456+00:00",
  expires_at: null,
  status: "active",
  archived_at: null,
  archived_reason: null,
  ...changes,
});

describe("notes", () => {
  const call = vi.fn<typeof fetch>();
  beforeEach(() => vi.stubGlobal("fetch", call));
  afterEach(() => {
    vi.unstubAllGlobals();
    call.mockReset();
  });

  it("asks for stopped notes and for the page after the last one shown", async () => {
    call.mockResolvedValue(new Response("[]"));
    await listNotes("t", { q: "50% & more", stopped: true, after: note() });
    const query = new URL(String(call.mock.calls[0][0]), "http://x").searchParams;
    expect(Object.fromEntries(query)).toEqual({
      status: "archived",
      limit: "50",
      q: "50% & more",
      before: "2027-01-01T10:00:00.123456+00:00",
      before_id: "n1",
    });
  });

  it("says in plain words why a note was not saved", async () => {
    call.mockResolvedValue(new Response('{"detail":"looks_like_secret"}', { status: 422 }));
    await expect(addNote("t", "x")).rejects.toThrow("password or a key");
    call.mockResolvedValue(new Response('{"detail":"conflict"}', { status: 409 }));
    await expect(correctNote("t", note(), "x")).rejects.toThrow("Somebody else");
    call.mockResolvedValue(new Response('{"detail":"conflict"}', { status: 409 }));
    await expect(deleteNote("t", "n1")).rejects.toThrow("stays here");
  });

  it("keeps the end date of a note that is corrected", async () => {
    call.mockResolvedValue(new Response("{}"));
    await correctNote("t", note({ expires_at: "2027-02-01T00:00:00Z" }), "x");
    expect(JSON.parse(String(call.mock.calls[0][1]?.body)).expires_at).toBe("2027-02-01T00:00:00Z");
  });

  it("names where a note came from", () => {
    expect(noteDocument(note({ source_ref: `knowledge:${DOC}:v2#s1` }))).toBe(DOC);
    expect(noteDocument(note({ source_ref: "caller:task:1" }))).toBeNull();
    expect(noteOrigin(note())).toBe("Added by hand");
    expect(noteOrigin(note({ source_kind: "conversation", verification: "unverified" }))).toBe(
      "From a task, not confirmed",
    );
  });
});

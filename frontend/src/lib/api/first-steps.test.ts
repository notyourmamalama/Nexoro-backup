import { afterEach, describe, expect, it, vi } from "vitest";

import { firstSteps, isHidden, readFacts, setHidden, type Facts } from "./first-steps";

const chat = { id: "c1", message_count: 2 } as never;
const empty = { id: "c0", message_count: 0 } as never;
const facts = (over: Partial<Facts> = {}): Facts => ({
  document: false,
  emailed: false,
  canEmail: true,
  ...over,
});
const states = (...args: Parameters<typeof firstSteps>) =>
  firstSteps(...args).lines.map((l) => l.state);

describe("the first steps", () => {
  it("starts with nothing done; a chat without a message does not count", () => {
    const now = firstSteps(null, [empty], 0, facts());
    expect(now.lines.map((l) => l.state)).toEqual(["open", "open", "open", "open"]);
    expect([now.done, now.total, now.finished]).toEqual([0, 4, false]);
  });

  it("ticks each line from its own fact only", () => {
    expect(states("Salon", [], 0, facts())).toEqual(["done", "open", "open", "open"]);
    expect(states(null, [], 0, facts({ document: true }))).toEqual([
      "open",
      "done",
      "open",
      "open",
    ]);
    expect(states(null, [empty, chat], 0, facts())).toEqual(["open", "open", "done", "open"]);
    expect(states(null, [], 0, facts({ emailed: true }))).toEqual(["open", "open", "open", "done"]);
  });

  it("finishes without the email line only while email is known not to be set up", () => {
    const rest = { document: true };
    const waiting = firstSteps("Salon", [chat], 0, facts({ ...rest, canEmail: false }));
    expect(waiting.lines[3]).toMatchObject({ state: "waiting", path: null });
    expect([waiting.done, waiting.total, waiting.finished]).toEqual([3, 3, true]);
    expect(firstSteps("Salon", [chat], 0, facts(rest)).finished).toBe(false);
    expect(firstSteps("Salon", [chat], 0, facts({ ...rest, canEmail: null })).finished).toBe(false);
    expect(states(null, [], 0, facts({ emailed: true, canEmail: false }))[3]).toBe("done");
  });

  it("keeps a line open when its fact could not be read", () => {
    const unknown = { document: null, emailed: null, canEmail: null };
    expect(states(null, [], 0, unknown)).toEqual(["open", "open", "open", "open"]);
  });

  it("leads to the answer to email, or to the approval that waits", () => {
    const path = (...args: Parameters<typeof firstSteps>) => firstSteps(...args).lines[3].path;
    expect(path(null, [empty, chat], 0, facts())).toBe("/chat/c1");
    expect(path(null, [chat], 1, facts())).toBe("/approvals");
    expect(path(null, [], 0, facts())).toBe("/approvals");
  });
});

describe("reading the facts", () => {
  const agent = { id: "g1", enabled: true, lifecycle: "active" } as never;
  const tool = {
    tool_id: "gmail.send_message",
    available: true,
    connection_ids: ["k1"],
  };
  const serve = (over: Record<string, unknown> = {}) => {
    const answers: Record<string, unknown> = {
      "/knowledge/sources?limit=200": [{ status: "ready" }],
      "/approvals?status=consumed&limit=100": [{ tool_id: "gmail.send_message" }],
      "/channels": [{ id: "ch1", connection_id: "k1", status: "active" }],
      "/channels/ch1/assignments": [{ agent_id: "g1", can_send: true }],
      "/agents/g1/tools": [tool],
      ...over,
    };
    vi.stubGlobal("window", {
      sessionStorage: {
        getItem: () => JSON.stringify({ accessToken: "access", expiresAt: 4_000_000_000 }),
      },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const answer = answers[String(url).split("/tenants/t1")[1]];
        return answer === undefined
          ? new Response("{}", { status: 500 })
          : new Response(JSON.stringify(answer), {
              headers: { "content-type": "application/json" },
            });
      }),
    );
    return readFacts("t1", [agent]);
  };
  afterEach(() => vi.unstubAllGlobals());

  it("finds a document, a sent email and an agent that can send", async () => {
    expect(await serve()).toEqual({ document: true, emailed: true, canEmail: true });
  });

  it("does not count a removed document, another tool, or an agent that lacks one part", async () => {
    const none = await serve({
      "/knowledge/sources?limit=200": [{ status: "removed" }],
      "/approvals?status=consumed&limit=100": [{ tool_id: "slack.send_message" }],
      "/channels/ch1/assignments": [{ agent_id: "g1", can_send: false }],
    });
    expect(none).toEqual({ document: false, emailed: false, canEmail: false });
    for (const change of [
      { available: false },
      { connection_ids: ["other"] },
      { tool_id: "slack.send_message" },
    ])
      expect((await serve({ "/agents/g1/tools": [{ ...tool, ...change }] })).canEmail).toBe(false);
  });

  it("loses only the fact that failed", async () => {
    expect(await serve({ "/channels": undefined })).toEqual({
      document: true,
      emailed: true,
      canEmail: null,
    });
  });
});

describe("hiding", () => {
  afterEach(() => vi.unstubAllGlobals());
  it("is remembered per person and workspace, and works without storage", () => {
    const store = new Map<string, string>();
    vi.stubGlobal("window", {
      localStorage: {
        getItem: (k: string) => store.get(k) ?? null,
        setItem: (k: string, v: string) => void store.set(k, v),
        removeItem: (k: string) => void store.delete(k),
      },
    });
    setHidden("t1", "u1", true);
    expect([isHidden("t1", "u1"), isHidden("t1", "u2"), isHidden("t2", "u1")]).toEqual([
      true,
      false,
      false,
    ]);
    expect(store.size).toBe(1);
    setHidden("t1", "u1", false);
    expect([isHidden("t1", "u1"), store.size]).toEqual([false, 0]);
    vi.stubGlobal("window", {});
    setHidden("t3", "u1", true);
    expect(isHidden("t3", "u1")).toBe(true);
  });
});

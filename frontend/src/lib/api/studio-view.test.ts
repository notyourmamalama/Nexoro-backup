import { describe, expect, it } from "vitest";

import { ApiError } from "./client";
import { fetchReadiness } from "./health";
import { newConnection, newPlan, newSubscription, type TenantMonitor } from "./studio";
import {
  agentState,
  alerts,
  looksUnknown,
  notOffered,
  overall,
  parseSaved,
  remember,
  serverSaid,
  totals,
  workspaceRows,
  type Platform,
} from "./studio-view";

const A = "0a1b2c3d-0000-4000-8000-0123456789ab";
const B = "1a1b2c3d-0000-4000-8000-0123456789ab";
const agent = {
  id: "a1",
  coordinator: false,
  lifecycle: "active",
  enabled: true,
  staff_stopped: false,
  created_at: "2026-12-01T00:00:00Z",
};
const task = (status: string, agent_id = "a1") => ({
  id: `${agent_id}-${status}`,
  agent_id,
  status,
  error_code: null,
  attempts: 1,
  max_attempts: 3,
  created_at: "2026-12-01T00:00:00Z",
  started_at: null,
  completed_at: null,
});
const monitor = (over: Partial<TenantMonitor> = {}): TenantMonitor => ({
  agents: [agent],
  queue: {},
  errors: {},
  recent: [],
  usage: [],
  ...over,
});
const good: Platform = {
  checkedAt: 1,
  api: true,
  version: "1",
  checks: { database: true },
  stopped: false,
};

describe("notOffered", () => {
  it("is only a missing address, never a refusal or an outage", () => {
    expect([404, 405].map((s) => notOffered(new ApiError(s, "x")))).toEqual([true, true]);
    expect([403, 422, 503].some((s) => notOffered(new ApiError(s, "x")))).toBe(false);
    expect(notOffered(new Error("offline"))).toBe(false);
  });
});

describe("agentState", () => {
  it("tells running, active, idle and failed apart from the agent's own tasks", () => {
    expect(agentState(agent, [task("failed"), task("running")])).toBe("running");
    expect(agentState(agent, [task("completed"), task("awaiting_approval")])).toBe("active");
    expect(agentState(agent, [task("failed"), task("completed")])).toBe("failed");
    expect(agentState(agent, [task("completed"), task("failed")])).toBe("idle");
    expect(agentState(agent, [task("running", "someone-else")])).toBe("idle");
  });

  it("puts a stop, a switch-off and retirement before what its tasks say", () => {
    const running = [task("running")];
    expect(agentState({ ...agent, staff_stopped: true }, running)).toBe("suspended");
    expect(agentState({ ...agent, enabled: false }, running)).toBe("disabled");
    expect(agentState({ ...agent, lifecycle: "retired", staff_stopped: true }, running)).toBe(
      "retired",
    );
  });
});

describe("totals", () => {
  it("adds the server's decimal strings as numbers and leaves out retired agents", () => {
    const usage = (category: string, quantity: string) => ({
      agent_id: null,
      category,
      unit: "token",
      quantity,
    });
    const one = monitor({
      agents: [agent, { ...agent, id: "a2", lifecycle: "retired" }],
      queue: { running: 2, awaiting_approval: 1, failed: 3 },
      usage: [usage("model_input_tokens", "100.000000"), usage("model_output_tokens", "20")],
    });
    expect(totals([one, one])).toEqual({
      agents: 2,
      running: 4,
      approvals: 2,
      failed: 6,
      input: 200,
      output: 40,
      runs: 0,
      tools: 0,
    });
  });
});

describe("the saved list", () => {
  it("drops anything that is not a well formed entry", () => {
    expect(parseSaved(null)).toEqual([]);
    expect(parseSaved("{not json")).toEqual([]);
    expect(parseSaved('{"id":1}')).toEqual([]);
    expect(
      parseSaved(JSON.stringify([null, { id: "<script>" }, { id: A, status: "odd" }])),
    ).toEqual([{ id: A, createdAt: null, addedAt: 0, status: null, statusAt: null }]);
  });

  it("adds a workspace once and keeps what it knew when it is opened again", () => {
    const made = remember([], A, 10, { createdAt: 10, status: "active", statusAt: 10 });
    expect(remember(made, A, 20)).toEqual(made);
    expect(remember(made, A, 20, { status: "suspended", statusAt: 20 })[0]).toMatchObject({
      createdAt: 10,
      status: "suspended",
    });
  });

  it("searches, filters and sorts, with unknown values last", () => {
    const list = remember(remember([], A, 1, { status: "suspended" }), B, 2);
    const ids = (...args: [string, string, "added" | "agents"]) =>
      workspaceRows(list, { [A]: monitor() }, ...args).map((r) => r.saved.id);
    expect(ids("", "all", "added")).toEqual([B, A]);
    expect(ids("", "all", "agents")).toEqual([A, B]);
    expect(ids(" 0A1B", "all", "added")).toEqual([A]);
    expect(ids("", "suspended", "added")).toEqual([A]);
    expect(ids("", "unknown", "added")).toEqual([B]);
  });

  it("does not take an empty answer for a real workspace", () => {
    expect(looksUnknown(monitor({ agents: [] }))).toBe(true);
    expect(looksUnknown(monitor())).toBe(false);
  });
});

describe("overall", () => {
  it("is healthy only when every answer is good", () => {
    expect(overall(good)).toBe("healthy");
    expect(overall({ ...good, checkedAt: null })).toBe("checking");
    expect(overall({ ...good, api: null })).toBe("down");
    expect(overall({ ...good, stopped: true })).toBe("stopped");
    expect(overall({ ...good, checks: { database: true, auth: false } })).toBe("degraded");
    expect(overall({ ...good, checks: null })).toBe("unknown");
    expect(overall({ ...good, checks: {} })).toBe("unknown");
    expect(overall({ ...good, stopped: null })).toBe("unknown");
  });
});

describe("alerts", () => {
  it("names each problem once, worst first, and counts budget stops apart from other failures", () => {
    const list = alerts(
      { ...good, checks: { model_keys: false } },
      {
        [A]: monitor({
          agents: [{ ...agent, staff_stopped: true }],
          queue: { failed: 3, awaiting_approval: 1 },
          errors: { token_budget_exhausted: 1 },
        }),
      },
    );
    expect(list.map((a) => a.text)).toEqual([
      "The model keys check is failing.",
      "1 task ran out of token budget.",
      "2 tasks failed.",
      "1 agent is stopped.",
      "1 task waits for the client's approval.",
    ]);
  });

  it("is empty when all is well", () => {
    expect(alerts(good, { [A]: monitor({ queue: { completed: 4 } }) })).toEqual([]);
  });
});

describe("serverSaid", () => {
  it("shows a sentence from the server but never a bare code", () => {
    const retry = "The invitation was sent but the client was not created. Retry with user id x.";
    expect(serverSaid(new ApiError(502, "general", retry))).toBe(retry);
    expect(serverSaid(new ApiError(503, "general", "database_unavailable"))).toBeNull();
    expect(serverSaid(new ApiError(422, "general"))).toMatch(/refused these details/);
    expect(serverSaid(new ApiError(422, "general", "Invalid reference"))).toMatch(/Check the ids/);
    expect(serverSaid(new Error("x"))).toBeNull();
  });
});

describe("plans and subscriptions", () => {
  it("builds a plan with empty limits as none, and refuses bad ones", () => {
    const limits = { agents: "5", desktops: "", tasks: "2" };
    expect(newPlan("growth", " Growth ", true, limits, true)).toEqual({
      path: "/api/v1/admin/plans/growth",
      body: {
        name: "Growth",
        mailboxes_enabled: true,
        max_agents: 5,
        max_desktops: null,
        max_concurrent_tasks: 2,
        active: true,
      },
    });
    expect(newPlan("../x", "X", true, limits, true)).toMatch(/plan code/);
    expect(newPlan("growth", "X", true, { ...limits, tasks: "0" }, true)).toMatch(/limit/);
    expect(newPlan("growth", "X", true, { ...limits, agents: "1.5" }, true)).toMatch(/limit/);
  });

  it("builds a subscription, with 7 days of grace unless told otherwise", () => {
    expect(newSubscription(A, "growth", "past_due", "")).toEqual({
      path: `/api/v1/admin/tenants/${A}/subscription`,
      body: { plan: "growth", state: "past_due", grace_days: 7 },
    });
    expect(newSubscription(A, "growth", "paused", "")).toMatch(/state/);
    expect(newSubscription(A, "growth", "active", "91")).toMatch(/grace/);
    expect(newSubscription("x", "growth", "active", "")).toMatch(/UUID/);
  });
});

describe("newConnection with a signing secret", () => {
  it("sends the secret only when one is given", () => {
    const base = newConnection(A, "agentmail", "Mail", "am_12345678");
    expect(typeof base === "object" && "signing_secret" in base.body).toBe(false);
    expect(newConnection(A, "slack", "Slack", "xoxb-12345678", "s".repeat(32))).toMatchObject({
      body: { signing_secret: "s".repeat(32) },
    });
    expect(newConnection(A, "slack", "Slack", "xoxb-12345678", "short")).toMatch(/signing/);
  });
});

describe("fetchReadiness", () => {
  const answer = (status: number, body: unknown) => ({
    fetchImpl: async () => new Response(JSON.stringify(body), { status }),
  });

  it("reads which checks fail from a 503", async () => {
    const body = { status: "not_ready", checks: { database: false, auth: true } };
    await expect(fetchReadiness("http://api", answer(503, body))).resolves.toEqual(body);
  });

  it("refuses an answer it cannot read", async () => {
    await expect(fetchReadiness("http://api", answer(500, {}))).rejects.toThrow("500");
    await expect(
      fetchReadiness("http://api", answer(200, { status: "ready", checks: { database: "yes" } })),
    ).rejects.toThrow("unexpected");
  });
});

import { describe, expect, it } from "vitest";

import {
  ACCESS_TEXT,
  PLACEHOLDERS,
  agentStatus,
  assignable,
  buildTeam,
  FIXED_HANDLE,
  canManage,
  canProvisionIdentity,
  handleError,
  identityState,
  providerActivity,
  suggestHandle,
  syncSummary,
  skillBody,
  skillError,
  type AssignedSkill,
  builtinCapabilities,
  agentWork,
  toActivity,
  type TaskRow,
} from "./agents";
import type { Agent } from "./nexoro";

const agent = (id: string, over: Partial<Agent> = {}): Agent => ({
  id,
  name: id,
  description: "",
  enabled: true,
  coordinator: false,
  ...over,
});
const task = (id: string, over: Partial<TaskRow> = {}): TaskRow => ({
  id,
  title: id,
  status: "completed",
  agent_id: null,
  parent_task_id: null,
  delegated_by_agent_id: null,
  conversation_id: null,
  depth: 0,
  error_code: null,
  created_at: "2026-01-01T00:00:00Z",
  completed_at: null,
  ...over,
});

describe("buildTeam", () => {
  it("puts the Lead first and hangs specialists beneath it", () => {
    const roots = buildTeam([
      agent("b-spec"),
      agent("lead", { coordinator: true }),
      agent("a-spec"),
    ]);
    expect(roots.map((r) => r.agent.id)).toEqual(["lead"]);
    expect(roots[0].children.map((c) => c.agent.id)).toEqual(["a-spec", "b-spec"]);
  });

  it("honours a recorded parent and survives a parent that does not exist or a self-parent", () => {
    const roots = buildTeam([
      agent("lead", { coordinator: true }),
      agent("mid"),
      agent("leaf", { parent_agent_id: "mid" }),
      agent("orphan", { parent_agent_id: "gone" }),
      agent("self", { parent_agent_id: "self" }),
    ]);
    const mid = roots[0].children.find((c) => c.agent.id === "mid")!;
    expect(mid.children.map((c) => c.agent.id)).toEqual(["leaf"]);
    expect(roots[0].children.map((c) => c.agent.id).sort()).toEqual(["mid", "orphan", "self"]);
  });

  it("shows every agent even with no Lead", () => {
    expect(buildTeam([agent("x"), agent("y")]).map((r) => r.agent.id)).toEqual(["x", "y"]);
  });
});

describe("status and activity", () => {
  it("reports retired, disabled, working, waiting and ready from what is known", () => {
    expect(agentStatus(agent("a", { lifecycle: "retired" }), "working").label).toBe("Retired");
    expect(agentStatus(agent("a", { enabled: false }), "working").label).toBe("Disabled");
    expect(agentStatus(agent("a"), "working").label).toBe("Working");
    expect(agentStatus(agent("a"), "waiting").label).toBe("Waiting for approval");
    expect(agentStatus(agent("a"), "idle").label).toBe("Ready");
  });

  it("never calls an agent ready when its tasks could not be read", () => {
    expect(agentStatus(agent("a"), "unknown").label).toBe("Status unavailable");
  });

  it("reads each agent's work from its own unfinished tasks", () => {
    const work = agentWork([
      task("1", { agent_id: "a", status: "running" }),
      task("2", { agent_id: "a", status: "awaiting_approval" }),
      task("3", { agent_id: "b", status: "awaiting_approval" }),
      task("4", { agent_id: "c", status: "completed" }),
      task("5", { agent_id: null, status: "queued" }),
    ]);
    expect([...work]).toEqual([
      ["a", "working"],
      ["b", "waiting"],
    ]);
  });

  it("orders newest first and follows a delegated task through its root", () => {
    const rows = toActivity([
      task("old", { created_at: "2026-01-01T00:00:00Z" }),
      task("new", { created_at: "2026-02-01T00:00:00Z", parent_task_id: "root" }),
    ]);
    expect(rows.map((r) => [r.id, r.kind, r.root])).toEqual([
      ["new", "delegated", "root"],
      ["old", "own", "old"],
    ]);
  });
});

describe("skill assignment", () => {
  const skill = (id: string, enabled = true) => ({
    id,
    name: id,
    description: "",
    enabled,
    latest_version: 2,
  });
  const assigned = (id: string): AssignedSkill => ({
    skill_id: id,
    skill_name: id,
    version: 1,
    skill: { required_tools: [] },
  });

  it("offers only enabled skills the agent does not already have", () => {
    const all = [skill("a"), skill("b"), skill("off", false)];
    expect(assignable(all, [assigned("a")]).map((s) => s.id)).toEqual(["b"]);
  });

  it("only owners and members get the edit buttons", () => {
    expect(["owner", "member", "viewer", undefined].map(canManage)).toEqual([
      true,
      true,
      false,
      false,
    ]);
  });

  it("builds the request the backend accepts: trimmed text, distinct tool refs, text contracts", () => {
    const body = skillBody({
      name: "  Triage ",
      description: " ",
      instructions: " Sort mail ",
      tools: ["gmail.list_messages"],
    });
    expect(body).toMatchObject({
      name: "Triage",
      description: "",
      instructions: "Sort mail",
      required_tools: [{ name: "gmail.list_messages" }],
      input_schema: { type: "object", required: ["request"] },
      output_schema: { type: "object", required: ["result"] },
    });
  });

  it("refuses a skill with no name or no instructions before calling the server", () => {
    const base = { name: "x", description: "", instructions: "y", tools: [] };
    expect(skillError(base)).toBeNull();
    expect(skillError({ ...base, name: " " })).toMatch(/name/);
    expect(skillError({ ...base, instructions: "" })).toMatch(/what the skill does/);
  });
});

describe("what is claimed", () => {
  it("only the Lead can delegate or report; a specialist never claims either", () => {
    const ids = (a: Agent) => builtinCapabilities(a).map((c) => c.id);
    expect(ids(agent("l", { coordinator: true }))).toEqual(
      expect.arrayContaining(["delegate_task", "create_report"]),
    );
    expect(ids(agent("s"))).not.toContain("delegate_task");
    expect(ids(agent("s"))).not.toContain("create_report");
  });

  it("every access reason has customer text, and only ok says available", () => {
    for (const [reason, text] of Object.entries(ACCESS_TEXT)) {
      expect(text.length).toBeGreaterThan(10);
      expect(text.startsWith("Available")).toBe(reason === "ok");
    }
  });

  it("lists what is not built, so nothing is mistaken for a feature", () => {
    expect(PLACEHOLDERS.map((p) => p.id)).toEqual(
      expect.arrayContaining(["connect_account", "edit_permissions", "desktop"]),
    );
  });
});

describe("external identity", () => {
  const conn = (status: "active" | "revoked" | "expired") => ({
    id: "c",
    connector_id: "agentidentity",
    label: "x",
    status,
    scopes: [],
  });
  const box = (status: "active" | "deactivated") => ({
    channel_id: "ch",
    kind: "email",
    address: "a@b.co",
    shared: false,
    status,
    can_send: false,
  });

  it("derives the state from what the platform records, never from a guess", () => {
    expect(identityState(undefined, undefined)).toBe("not_connected");
    expect(identityState(conn("revoked"), undefined)).toBe("not_connected");
    expect(identityState(conn("active"), undefined)).toBe("not_provisioned");
    expect(identityState(conn("active"), box("active"))).toBe("active");
    expect(identityState(conn("revoked"), box("active"))).toBe("disconnected");
    expect(identityState(conn("expired"), box("active"))).toBe("disconnected");
    expect(identityState(conn("active"), box("deactivated"))).toBe("disconnected");
    expect(identityState(undefined, box("active"))).toBe("disconnected");
  });

  it("only offers handles the provider accepts, and suggests one from the agent's name", () => {
    expect(handleError("research")).toBeNull();
    expect(handleError("research-agent-2")).toBeNull();
    for (const bad of ["", "Research", "a b", "-x", "x-", "x--y", "x".repeat(64)]) {
      expect(handleError(bad)).not.toBeNull();
    }
    expect(suggestHandle("Research Agent")).toBe("research-agent");
    expect(suggestHandle("  Sales & Leads Agent! ")).toBe("sales-leads-agent");
    expect(handleError(suggestHandle("Research Agent"))).toBeNull();
  });

  it("shows only this provider's tool calls as provider activity", () => {
    const e = (tool: string) => ({
      id: tool,
      tool_id: tool,
      status: "succeeded",
      error_code: null,
      task_id: null,
      created_at: "2026-01-01T00:00:00Z",
    });
    expect(
      providerActivity([e("agentidentity.create_draft"), e("agentmail.send_message")]).map(
        (x) => x.tool_id,
      ),
    ).toEqual(["agentidentity.create_draft"]);
  });

  it("offers the mailbox action only for the agent the fixed handle names", () => {
    expect(FIXED_HANDLE).toBe("research-agent");
    expect(handleError(FIXED_HANDLE)).toBeNull();
    expect(canProvisionIdentity("Research Agent")).toBe(true);
    for (const name of ["Lead Agent", "Customer Support Agent", "Research", "Research Agent 2"]) {
      expect(canProvisionIdentity(name)).toBe(false);
    }
  });

  it("reports a mailbox check in words, including the case where nothing could be stored", () => {
    expect(syncSummary({ stored: 1, duplicate: 0 })).toBe("Checked: 1 new, 0 already stored.");
    expect(syncSummary({ stored: 0, duplicate: 2 })).toBe("Checked: 0 new, 2 already stored.");
    expect(syncSummary({ stored: 0, duplicate: 0 })).toMatch(/no message could be stored/);
  });
});

import { describe, expect, it } from "vitest";

import type { Agent } from "./nexoro";
import {
  activity,
  connectors,
  currentTask,
  delegatedTo,
  mascot,
  officeStatus,
  neighbour,
  onDesktop,
  ownChat,
  workforce,
} from "./office";
import { plainTitle } from "./task-view";
import type { Task } from "./tasks";

const agent = (id: string, over: Partial<Agent> = {}): Agent => ({
  id,
  name: id.toUpperCase(),
  description: "",
  enabled: true,
  coordinator: false,
  ...over,
});
const lead = agent("lead", { coordinator: true });

const task = (id: string, over: Partial<Task> = {}): Task => ({
  id,
  title: `Task ${id}`,
  description: "",
  status: "completed",
  agent_id: null,
  parent_task_id: null,
  conversation_id: null,
  origin: "api",
  idempotency_key: null,
  error_code: null,
  created_at: "2026-12-05T10:00:00Z",
  updated_at: "2026-12-05T10:00:00Z",
  started_at: null,
  completed_at: null,
  ...over,
});

describe("workforce", () => {
  it("puts the Lead on top and every working specialist beneath it", () => {
    const w = workforce([agent("b"), agent("a"), lead, agent("old", { lifecycle: "retired" })]);
    expect(w.lead?.id).toBe("lead");
    expect(w.workers.map((x) => [x.agent.id, x.manager, x.linked])).toEqual([
      ["a", null, true],
      ["b", null, true],
    ]);
    expect(w.retired.map((a) => a.id)).toEqual(["old"]);
  });

  it("names the manager of a specialist that does not report to the Lead directly", () => {
    const w = workforce([lead, agent("a"), agent("b", { parent_agent_id: "a" })]);
    expect(w.workers.map((x) => [x.agent.id, x.manager])).toEqual([
      ["a", null],
      ["b", "A"],
    ]);
  });

  it("draws no reporting line where there is no Lead, and hides nobody", () => {
    const w = workforce([agent("a"), agent("b")]);
    expect(w.lead).toBeNull();
    expect(w.workers.map((x) => x.linked)).toEqual([false, false]);
  });
});

describe("mascots", () => {
  const nine = "abcdefghi".split("").map((id) => agent(id));

  it("gives the first eight specialists different faces, then starts again", () => {
    expect(nine.map((a) => mascot([lead, ...nine], a.id))).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 1]);
  });

  it("keeps a face when another agent retires or joins", () => {
    const later = [{ ...nine[0], lifecycle: "retired" as const }, nine[1], lead, agent("new")];
    expect(mascot(later, "b")).toBe(2);
  });
});

describe("what an agent is doing", () => {
  it("prefers running work, then an approval wait, then the queue", () => {
    const list = [
      task("q", { agent_id: "a", status: "queued" }),
      task("w", { agent_id: "a", status: "awaiting_approval" }),
      task("r", { agent_id: "a", status: "running" }),
      task("done", { agent_id: "a" }),
    ];
    expect(currentTask(list, "a")?.id).toBe("r");
    expect(currentTask(list.slice(0, 2), "a")?.id).toBe("w");
    expect(currentTask([list[3]], "a")).toBeNull();
    expect(currentTask(list, "b")).toBeNull();
  });

  it("goes round the team, and nowhere when there is no one else", () => {
    const team = [lead, agent("a"), agent("b")];
    expect(neighbour(team, "b", 1)).toBe(lead);
    expect(neighbour(team, "lead", -1)?.id).toBe("b");
    expect(neighbour(team, "a", 1)?.id).toBe("b");
    expect(neighbour([lead], "lead", 1)).toBeNull();
    expect(neighbour(team, "gone", 1)).toBeNull();
  });

  it("opens the newest chat with that agent, never one about a customer", () => {
    const chat = (id: string, agent_id: string, subject_ref: string | null = null) => ({
      id,
      title: null,
      agent_id,
      subject_ref,
      message_count: 1,
      created_at: "2026-12-05T10:00:00Z",
    });
    const all = [chat("1", "b"), chat("2", "a", "customer:7"), chat("3", "a"), chat("4", "a")];
    expect(ownChat(all, "a")?.id).toBe("3");
    expect(ownChat(all.slice(0, 2), "a")).toBeNull();
  });

  it("has a screen to watch only while a desktop task runs or is paused", () => {
    const screen = ["computer.screenshot"];
    expect(onDesktop(task("t", { status: "running", tool_scope: screen }))).toBe(true);
    expect(onDesktop(task("t", { status: "paused", tool_scope: screen }))).toBe(true);
    expect(onDesktop(task("t", { status: "awaiting_approval", tool_scope: screen }))).toBe(false);
    expect(onDesktop(task("t", { status: "running", tool_scope: ["browser.navigate"] }))).toBe(
      false,
    );
    expect(onDesktop(task("t", { status: "running" }))).toBe(false);
  });

  it("says the Lead is coordinating while a specialist does delegated work", () => {
    const list = [
      task("p", { agent_id: "lead" }),
      task("c", {
        agent_id: "a",
        status: "running",
        origin: "delegation",
        delegated_by_agent_id: "lead",
      }),
    ];
    expect(officeStatus(lead, list)).toMatchObject({ label: "Coordinating", live: true });
    expect(officeStatus(agent("a"), list)).toMatchObject({ label: "Working", live: true });
    expect(officeStatus(agent("b"), list)).toMatchObject({ label: "Ready", live: false });
    expect([...delegatedTo(list)]).toEqual(["a"]);
  });

  it("never guesses: unread tasks, disabled and waiting agents are not shown as working", () => {
    expect(officeStatus(agent("a"), null)).toMatchObject({
      label: "Status unavailable",
      live: false,
    });
    const busy = [task("r", { agent_id: "a", status: "running" })];
    expect(officeStatus(agent("a", { enabled: false }), busy)).toMatchObject({
      label: "Disabled",
      live: false,
    });
    const waiting = [task("w", { agent_id: "a", status: "awaiting_approval" })];
    expect(officeStatus(agent("a"), waiting)).toMatchObject({
      label: "Waiting for approval",
      live: false,
    });
  });
});

describe("activity", () => {
  it("shows the client's own words, not the platform's prefixes", () => {
    expect(plainTitle("Consolidate: Reply: Plan the launch")).toBe("Plan the launch");
    expect(plainTitle("Reply: Plan the launch")).toBe("Plan the launch");
    expect(plainTitle("Plan the launch")).toBe("Plan the launch");
  });

  it("tells the hand-over and the outcome, newest first", () => {
    const rows = activity(
      [
        task("p", { agent_id: "lead", completed_at: "2026-12-05T10:01:00Z" }),
        task("c", {
          agent_id: "a",
          status: "failed",
          origin: "delegation",
          parent_task_id: "p",
          delegated_by_agent_id: "lead",
          created_at: "2026-12-05T10:00:30Z",
          completed_at: "2026-12-05T10:02:00Z",
        }),
      ],
      [lead, agent("a")],
    );
    expect(rows.map((r) => [r.who, r.what, r.taskId])).toEqual([
      ["A", "could not finish", "c"],
      ["LEAD", "finished", "p"],
      ["LEAD", "handed work to A", "c"],
      ["Your office", "received a request", "p"],
    ]);
  });
});

describe("connecting lines", () => {
  const at = (id: string, x: number, top: number) => ({
    id,
    x,
    top,
    left: x - 28,
    mid: top + 28,
  });

  it("drops straight to a specialist right under the Lead", () => {
    const { a } = connectors({ x: 100, bottom: 50 }, [at("a", 100, 120)]);
    expect(a.startsWith("M100 50")).toBe(true);
    expect(a.endsWith("L100 120")).toBe(true);
    expect(a).not.toContain("NaN");
  });

  it("passes a second row through the gap between two of the first, never through one", () => {
    const row = [at("a", 100, 120), at("b", 300, 120), at("c", 500, 120), at("d", 300, 320)];
    const xs = [...connectors({ x: 300, bottom: 50 }, row).d.matchAll(/[ML](\d+) (\d+)/g)]
      .map((m) => [Number(m[1]), Number(m[2])] as const)
      .filter(([, y]) => y >= 120 && y <= 280)
      .map(([x]) => x);
    expect(xs.length).toBeGreaterThan(0);
    for (const x of xs) expect([100, 300, 500]).not.toContain(x);
  });

  it("runs down the side of a single column and reaches each one from the left", () => {
    const list = connectors({ x: 180, bottom: 50 }, [at("a", 60, 100), at("b", 60, 200)]);
    expect(list.b.startsWith("M18 50")).toBe(true);
    expect(list.b.endsWith("L32 228")).toBe(true);
  });

  it("copes with nobody to connect", () => {
    expect(connectors({ x: 0, bottom: 0 }, [])).toEqual({});
  });
});

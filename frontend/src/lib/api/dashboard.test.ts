import { createElement, Fragment } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { Notifications, TaskLists, type Part } from "../../components/dashboard-view";
import { needsDecision, notices, requests } from "./dashboard";
import { allRead, isUnread, type Marks } from "./notices";
import type { Approval, Task } from "./tasks";

const NOW = Date.parse("2026-12-05T12:00:00Z");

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

const approval = (id: string, over: Partial<Approval> = {}): Approval => ({
  id,
  task_id: "t",
  agent_id: "a",
  connection_id: "c",
  tool_id: "x.y",
  payload: {},
  payload_digest: "d",
  status: "pending",
  requested_by: "u",
  decided_by: null,
  decided_at: null,
  decision_reason: null,
  consumed_at: null,
  expires_at: "2026-12-05T13:00:00Z",
  created_at: "2026-12-05T11:00:00Z",
  ...over,
});

const ok = <T>(data: T): Part<T> => ({ state: "ok", data });
const render = (tasks: Part<Task[]>, approvals: Part<Approval[]>) =>
  renderToStaticMarkup(
    createElement(
      Fragment,
      null,
      createElement(Notifications, { tenantId: "T", tasks, approvals, now: NOW }),
      createElement(TaskLists, { tenantId: "T", tasks }),
    ),
  );
const count = (html: string, id: string) =>
  new RegExp(`data-testid="${id}-count">[^0-9]*([0-9]+)`).exec(html)?.[1];

describe("dashboard data", () => {
  it("counts a request as active while any delegated part or consolidation is unfinished", () => {
    const list = requests([
      task("lead"),
      task("child", { parent_task_id: "lead", origin: "delegation", status: "running" }),
      task("lead2", { created_at: "2026-12-05T09:00:00Z" }),
      task("synth", { idempotency_key: "synth:lead2", status: "queued" }),
      task("done", { created_at: "2026-12-05T08:00:00Z" }),
      task("queued", { status: "queued", created_at: "2026-12-05T07:00:00Z" }),
    ]);
    expect(list.map((r) => [r.task.id, r.active, r.label])).toEqual([
      ["lead", true, "In progress"],
      ["lead2", true, "In progress"],
      ["done", false, "Completed"],
      ["queued", true, "Queued"],
    ]);
  });

  it("says a request awaits approval when any part of it does", () => {
    const [r] = requests([
      task("lead"),
      task("child", { parent_task_id: "lead", status: "awaiting_approval" }),
    ]);
    expect(r).toMatchObject({ active: true, label: "Awaiting your approval" });
  });

  it("leaves out expired and decided approvals", () => {
    const list = [
      approval("a"),
      approval("old", { expires_at: "2026-12-05T11:59:00Z" }),
      approval("no", { status: "rejected" }),
    ];
    expect(needsDecision(list, NOW).map((a) => a.id)).toEqual(["a"]);
  });
});

describe("dashboard rendering", () => {
  const tasks = [task("one", { status: "running" }), task("two")];

  it("shows the active count and the recent list from the task data", () => {
    const html = render(ok(tasks), ok([]));
    expect(count(html, "active")).toBe("1");
    expect(html).toContain('href="/app/T/tasks/one"');
    expect(html).toContain('href="/app/T/tasks/two"');
  });

  it("shows the approval count from the approval data", () => {
    const html = render(ok([]), ok([approval("a"), approval("b")]));
    expect(count(html, "approvals")).toBe("2");
  });

  it("has an empty state for active tasks", () => {
    expect(render(ok([task("two")]), ok([]))).toContain("No task is running right now.");
  });

  it("has an empty state for recent tasks", () => {
    expect(render(ok([]), ok([]))).toContain("No tasks yet.");
  });

  it("has an empty state for notifications", () => {
    expect(render(ok([]), ok([]))).toContain("No notifications.");
  });

  it("shows no count and no empty claim while loading", () => {
    const html = render({ state: "loading" }, { state: "loading" });
    expect(html).toContain("Loading…");
    expect(html).not.toContain("-count");
    expect(html).not.toContain("No notifications");
    expect(html).not.toContain("No task");
  });

  it("shows a failure without hiding the list that did load, and without a count", () => {
    const html = render(ok(tasks), { state: "error", message: "Could not load approvals." });
    expect(html).toContain("Could not load approvals.");
    expect(html).not.toContain("approvals-count");
    expect(html).not.toContain("No notifications");
    expect(count(html, "active")).toBe("1");
  });
});

describe("notifications", () => {
  it("lists approvals first, then finished and failed requests once each", () => {
    const tasks = [
      task("done"),
      task("broke", { status: "failed", error_code: "approval_rejected" }),
      task("lead"),
      task("child", { parent_task_id: "lead", origin: "delegation" }),
      task("synth", { idempotency_key: "synth:lead", status: "failed" }),
      task("part", { created_at: "2026-12-05T09:00:00Z" }),
      task("lost", { parent_task_id: "part", origin: "delegation", status: "failed" }),
      task("t", { status: "awaiting_approval" }),
      task("stopped", { status: "cancelled" }),
      task("old", { updated_at: "2026-11-01T00:00:00Z" }),
      task("busy", { status: "running" }),
    ];
    const list = notices(tasks, [approval("a"), approval("a2", { status: "approved" })], NOW);
    expect(list.map((n) => n.key).sort()).toEqual(
      ["approval:a", "failed:broke", "failed:lead", "failed:part", "ready:done"].sort(),
    );
    expect(list[0]).toMatchObject({ title: "Task t", path: "/approvals" });
    expect(list.find((n) => n.key === "failed:broke")?.text).toContain("rejected");
    expect(list.find((n) => n.key === "ready:done")?.path).toBe("/tasks/done");
  });

  it("marks what this person has not seen, and never a kind they switched off", () => {
    const marks: Marks = { read_until: "2026-12-05T09:00:00Z", read: ["seen"], off: ["failed"] };
    const at = (id: string, updated_at: string, over = {}) => task(id, { updated_at, ...over });
    const tasks = [
      at("new", "2026-12-05T09:00:01Z"),
      at("before", "2026-12-05T08:59:59Z"),
      at("seen", "2026-12-05T09:30:00Z"),
      at("broke", "2026-12-05T09:30:00Z", { status: "failed" }),
    ];
    const waits = approval("old", { created_at: "2026-12-04T11:00:00Z" }); // older than the record
    const list = notices(tasks, [waits], NOW, marks.off);
    expect(list.filter((n) => isUnread(n, marks)).map((n) => n.id)).toEqual(["old", "new"]);
    expect(list.map((n) => n.id)).not.toContain("broke");

    const all = allRead(list);
    expect(all).toEqual({ until: "2026-12-05T09:30:00Z", ids: ["old"] });
    const after = { ...marks, read_until: all.until!, read: all.ids };
    expect(list.some((n) => isUnread(n, after))).toBe(false);
    const late = notices([at("late", "2026-12-05T09:30:01Z")], [], NOW); // arrived before the click
    expect(isUnread(late[0], after)).toBe(true);

    const show = (over: object) =>
      renderToStaticMarkup(
        createElement(Notifications, {
          tenantId: "T",
          tasks: ok(tasks),
          approvals: ok([waits]),
          now: NOW,
          ...over,
        }),
      );
    expect(show({ marks }).match(/New: /g)).toHaveLength(2);
    expect(show({ marks })).toContain("Mark all as read");
    expect(show({ marks: after })).not.toMatch(/New: |Mark all/);
    expect(show({})).not.toMatch(/New: |Mark all/); // not known: shown as before, without marks
    expect(show({ decides: false })).toContain("Waits for an owner&#x27;s approval");
    expect(show({ decides: false })).not.toContain("your approval");
  });

  it("renders them with a link to the task or approval in this workspace", () => {
    const html = render(ok([task("done"), task("t", { status: "running" })]), ok([approval("a")]));
    expect(html).toContain("Result ready");
    expect(html).toContain("Needs your approval");
    expect(html).toContain('href="/app/T/tasks/done"');
    expect(html).toContain('href="/app/T/approvals"');
    expect(html).not.toContain("No notifications");
  });

  it("keeps what did load and never says there is nothing after a failure or while loading", () => {
    const failed: Part<Task[]> = { state: "error", message: "Could not load your tasks." };
    const html = render(failed, ok([approval("a")]));
    expect(html).toContain("An action by one of your agents");
    expect(html).toContain("Could not load your tasks.");
    for (const part of [failed, { state: "loading" } as const])
      expect(render(part, ok([]))).not.toContain("No notifications");
  });
});

import { describe, expect, it } from "vitest";

import type { FileInfo } from "./files";
import type { Message, TaskProgress } from "./nexoro";
import { buildTimeline, deliverables, needsApproval, turnTask } from "./timeline";

function progress(over: Partial<TaskProgress>): TaskProgress {
  return {
    schema_version: 1,
    task_id: "t",
    mode: "delegated",
    phase: "working",
    status: "completed",
    error_code: null,
    agent_name: "Lead Agent",
    consolidation_task_id: null,
    consolidation_status: null,
    children: [
      {
        task_id: "c1",
        agent_name: "Social Media Agent",
        title: "Posts",
        status: "running",
        error_code: null,
        attempts: 1,
      },
    ],
    updated_at: "2026-01-01T00:00:00Z",
    ...over,
  };
}

describe("buildTimeline", () => {
  it("marks the specialist as the active step while it works", () => {
    const steps = buildTimeline(progress({}));
    expect(steps.map((s) => [s.label, s.state])).toEqual([
      ["Request received", "done"],
      ["Lead Agent plans the work", "done"],
      ["Social Media Agent", "active"],
      ["Lead Agent writes the final answer", "waiting"],
      ["Final answer ready", "waiting"],
    ]);
  });

  it("is all done when completed", () => {
    const steps = buildTimeline(
      progress({
        phase: "completed",
        children: [
          {
            task_id: "c1",
            agent_name: "Social Media Agent",
            title: "Posts",
            status: "completed",
            error_code: null,
            attempts: 1,
          },
        ],
      }),
    );
    expect(steps.every((s) => s.state === "done")).toBe(true);
  });

  it("shows a failure at the specialist and never as completed", () => {
    const steps = buildTimeline(
      progress({
        phase: "failed",
        children: [
          {
            task_id: "c1",
            agent_name: "Social Media Agent",
            title: "Posts",
            status: "failed",
            error_code: "x",
            attempts: 3,
          },
        ],
      }),
    );
    expect(steps.find((s) => s.key === "c1")?.state).toBe("failed");
    expect(steps.at(-1)).toMatchObject({ label: "Could not be completed", state: "failed" });
  });

  it("has no specialist or answer step when the Lead answered itself", () => {
    const steps = buildTimeline(progress({ mode: "direct", phase: "completed", children: [] }));
    expect(steps.map((s) => s.key)).toEqual(["received", "plan", "done"]);
  });
});

describe("turnTask", () => {
  const msg = (role: Message["role"], task_id: string | null): Message => ({
    id: role + String(task_id),
    seq: 1,
    role,
    agent_id: null,
    content: "x",
    created_at: "",
    task_id,
  });

  it("is the task of the Lead's first reply after the staff message", () => {
    expect(turnTask([msg("staff", null), msg("agent", "root"), msg("agent", "synth")], 0)).toBe(
      "root",
    );
  });

  it("is null while there is no reply, and never borrows the next turn's task", () => {
    expect(turnTask([msg("staff", null)], 0)).toBeNull();
    expect(turnTask([msg("staff", null), msg("staff", null), msg("agent", "later")], 0)).toBeNull();
  });
});

describe("approval and deliverables", () => {
  const progress = {
    task_id: "root",
    status: "completed",
    consolidation_task_id: "synth",
    consolidation_status: "completed",
    children: [{ task_id: "child", status: "awaiting_approval" }],
  } as unknown as TaskProgress;

  it("notices an approval wait on any part of the request", () => {
    expect(needsApproval(progress)).toBe(true);
    expect(needsApproval({ ...progress, children: [] })).toBe(false);
    expect(
      needsApproval({ ...progress, children: [], consolidation_status: "awaiting_approval" }),
    ).toBe(true);
  });

  it("returns only files this request generated", () => {
    const file = (id: string, task_id: string | null, direction = "generated") =>
      ({ id, task_id, direction }) as FileInfo;
    const files = [
      file("a", "root"),
      file("b", "child"),
      file("c", "synth"),
      file("d", "other"),
      file("e", "root", "inbound"),
      file("f", null),
    ];
    expect(deliverables(progress, files).map((f) => f.id)).toEqual(["a", "b", "c"]);
  });
});

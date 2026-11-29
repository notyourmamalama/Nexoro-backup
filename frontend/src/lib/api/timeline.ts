/** Turns a task's progress into the ordered steps the customer sees. Pure, so it is easy to test. */

import type { Message, Phase, TaskProgress, TaskStatus } from "@/lib/api/nexoro";

export type StepState = "done" | "active" | "waiting" | "failed";
export type TimelineStep = { key: string; label: string; detail?: string; state: StepState };

const ORDER: Phase[] = ["queued", "planning", "working", "consolidating", "completed"];
const rank = (phase: Phase) => ORDER.indexOf(phase);

export function childState(status: TaskStatus): StepState {
  if (status === "completed") return "done";
  if (status === "failed" || status === "cancelled") return "failed";
  if (status === "running" || status === "retrying") return "active";
  return "waiting";
}

export function buildTimeline(p: TaskProgress): TimelineStep[] {
  const failed = p.phase === "failed" || p.phase === "cancelled";
  // How far the run got, so a failure marks the step it stopped at rather than everything.
  const reached = failed
    ? p.children.length > 0
      ? rank("working")
      : rank("planning")
    : rank(p.phase);
  const lead = p.agent_name ?? "Lead Agent";
  const state = (at: number): StepState =>
    at < reached
      ? "done"
      : at === reached
        ? failed
          ? "failed"
          : p.phase === "completed"
            ? "done"
            : "active"
        : "waiting";

  const steps: TimelineStep[] = [
    { key: "received", label: "Request received", state: "done" },
    { key: "plan", label: `${lead} plans the work`, state: state(rank("planning")) },
  ];
  for (const child of p.children) {
    steps.push({
      key: child.task_id,
      label: child.agent_name ?? "Specialist",
      detail: child.title,
      state: childState(child.status),
    });
  }
  if (p.mode === "delegated" || p.phase === "consolidating") {
    steps.push({
      key: "answer",
      label: `${lead} writes the final answer`,
      state: state(rank("consolidating")),
    });
  }
  steps.push({
    key: "done",
    label:
      p.phase === "failed"
        ? "Could not be completed"
        : p.phase === "cancelled"
          ? "Cancelled"
          : "Final answer ready",
    state: p.phase === "completed" ? "done" : failed ? "failed" : "waiting",
  });
  return steps;
}

/** The task a staff message started: carried by the Lead's first reply after it (the message itself has none). */
export function turnTask(messages: Message[], index: number): string | null {
  for (let i = index + 1; i < messages.length; i++) {
    if (messages[i].role !== "agent") return null;
    if (messages[i].task_id) return messages[i].task_id;
  }
  return null;
}

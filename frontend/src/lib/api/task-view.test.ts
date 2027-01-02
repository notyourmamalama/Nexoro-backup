import { describe, expect, it } from "vitest";

import type { Agent } from "./nexoro";
import type { ReplyProposal } from "./reply-view";
import {
  activityRows,
  auditRows,
  eventLabel,
  failureText,
  isActive,
  isCustomerTask,
  lastChange,
  filterStatuses,
  goalText,
  intendedAgent,
  refreshHead,
  newestFirst,
  orderedSteps,
  picturesNote,
  relatedProposals,
  STATUS_LABEL,
  stepLabel,
} from "./task-view";
import type { Approval, Step, Task, TaskEvent, TaskPicture } from "./tasks";

const task = (over: Partial<Task> = {}): Task => ({
  id: "t1",
  title: "Plan the launch",
  description: "Plan our launch week",
  status: "completed",
  agent_id: "a1",
  parent_task_id: null,
  conversation_id: "c1",
  origin: "api",
  idempotency_key: "turn:abc",
  error_code: null,
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:05:00Z",
  started_at: "2026-12-01T10:00:05Z",
  completed_at: "2026-12-01T10:05:00Z",
  ...over,
});
const proposal = (over: Partial<ReplyProposal> = {}): ReplyProposal =>
  ({
    id: "r1",
    agent_id: "a1",
    connection_id: "c1",
    origin_task_id: "t1",
    send_task_id: "t2",
    recipient: "jane@example.com",
    subject: "Re: Hello",
    body: "Hi",
    status: "sent",
    sent_at: "2026-12-01T10:30:00Z",
    message_id: "m-1",
    ...over,
  }) as ReplyProposal;

describe("starting a waiting draft task", () => {
  const agents = [{ id: "a1" }, { id: "a2" }] as Agent[];
  const waiting = task({
    status: "pending",
    agent_id: null,
    input: { intended_agent_id: "a2" },
  });

  it("names the agent the task was made for", () => {
    expect(intendedAgent(waiting, agents)?.id).toBe("a2");
  });

  it("offers nothing once assigned or ended, or when that agent is unknown", () => {
    expect(intendedAgent({ ...waiting, agent_id: "a2" }, agents)).toBeNull();
    expect(intendedAgent({ ...waiting, status: "cancelled" }, agents)).toBeNull();
    expect(intendedAgent({ ...waiting, input: { intended_agent_id: "gone" } }, agents)).toBeNull();
    expect(intendedAgent({ ...waiting, input: {} }, agents)).toBeNull();
  });
});

describe("task labels", () => {
  it("has a customer label for every backend status, including awaiting approval", () => {
    for (const s of [
      "pending",
      "queued",
      "running",
      "retrying",
      "awaiting_approval",
      "paused",
      "completed",
      "failed",
      "cancelled",
    ] as const)
      expect(STATUS_LABEL[s]).toBeTruthy();
    expect(STATUS_LABEL.awaiting_approval).toMatch(/approval/i);
  });
  it("knows which statuses are still moving", () => {
    expect(isActive("running")).toBe(true);
    expect(isActive("awaiting_approval")).toBe(true);
    expect(isActive("completed")).toBe(false);
    expect(isActive("failed")).toBe(false);
    expect(isActive("cancelled")).toBe(false);
  });
});

describe("which tasks a customer sees", () => {
  it("shows requests and email-draft tasks, newest first", () => {
    const a = task({ id: "a", created_at: "2026-12-01T09:00:00Z" });
    const b = task({
      id: "b",
      idempotency_key: "email-draft:e1",
      created_at: "2026-12-01T11:00:00Z",
    });
    expect(
      [a, b]
        .filter(isCustomerTask)
        .sort(newestFirst)
        .map((t) => t.id),
    ).toEqual(["b", "a"]);
  });
  it("hides delegated children and the send task behind an email proposal", () => {
    expect(isCustomerTask(task({ parent_task_id: "t0", origin: "delegation" }))).toBe(false);
    expect(isCustomerTask(task({ parent_task_id: "t0" }))).toBe(false);
    expect(isCustomerTask(task({ idempotency_key: "reply:abc", origin: "connector" }))).toBe(false);
    for (const key of ["synth:t1", "delegate:t1:abcd", "escalate:t1"])
      expect(isCustomerTask(task({ idempotency_key: key }))).toBe(false);
  });
  it("shows when a task last changed, preferring its completion time", () => {
    expect(lastChange(task())).toBe("2026-12-01T10:05:00Z");
    expect(lastChange(task({ completed_at: null, updated_at: "2026-12-01T10:02:00Z" }))).toBe(
      "2026-12-01T10:02:00Z",
    );
  });
});

describe("failures", () => {
  it("explains a failure in a plain sentence and never leaks an internal code", () => {
    expect(failureText("approval_rejected")).toMatch(/rejected/i);
    expect(failureText("pause_expired")).toMatch(/paused/i);
    expect(failureText("session_time_limit")).toMatch(/25 minutes/);
    for (const code of ["agent_stopped", "tenant_suspended", "execution_stopped"])
      expect(failureText(code)).toMatch(/Nexoro staff/);
    expect(failureText("outcome_unknown")).toMatch(/could not confirm/i);
    const unknown = failureText("weird_internal_code_42");
    expect(unknown).not.toContain("weird_internal_code_42");
    expect(failureText(null)).toBeTruthy();
  });
});

describe("email proposals and the audit history", () => {
  it("links a task to the proposals made from it or sent by it, and to nobody else's", () => {
    const mine = proposal();
    const other = proposal({ id: "r2", origin_task_id: "x", send_task_id: "y" });
    expect(relatedProposals("t1", [mine, other]).map((p) => p.id)).toEqual(["r1"]);
    expect(relatedProposals("t2", [mine, other]).map((p) => p.id)).toEqual(["r1"]);
    expect(relatedProposals("nope", [mine, other])).toEqual([]);
    const revision = proposal({ id: "r3", origin_task_id: "t2", send_task_id: "t3" });
    const later = proposal({ id: "r4", origin_task_id: "t3", send_task_id: "t4" });
    expect(relatedProposals("t1", [mine, revision, later, other]).map((p) => p.id)).toEqual([
      "r1",
      "r3",
      "r4",
    ]);
  });

  const events: TaskEvent[] = [
    {
      seq: 1,
      task_id: "t2",
      type: "approval.requested",
      agent_id: null,
      data: {},
      created_at: "2026-12-01T10:10:00Z",
    },
    {
      seq: 2,
      task_id: "t2",
      type: "approval.consumed",
      agent_id: null,
      data: {},
      created_at: "2026-12-01T10:30:00Z",
    },
  ];
  const approval = (over: Partial<Approval> = {}): Approval => ({
    id: "ap1",
    task_id: "t2",
    agent_id: "a1",
    connection_id: "c1",
    tool_id: "agentidentity.send_message",
    payload: {},
    payload_digest: "ad083573b6cab480d1ed832feb48ff4",
    status: "consumed",
    requested_by: "svc",
    decided_by: "owner1",
    decided_at: "2026-12-01T10:20:00Z",
    decision_reason: null,
    consumed_at: "2026-12-01T10:30:00Z",
    expires_at: "2026-12-02T10:10:00Z",
    created_at: "2026-12-01T10:10:00Z",
    ...over,
  });

  it("orders the history and names who decided, the exact version, and the provider outcome", () => {
    const rows = auditRows(proposal(), events, [approval()], "owner1");
    expect(rows.map((r) => r.when)).toEqual([...rows.map((r) => r.when)].sort());
    const decision = rows.find((r) => r.what.startsWith("Approved version ad083573b6ca"));
    expect(decision?.who).toBe("You");
    expect(
      rows.some((r) => r.what.includes("Accepted by the provider") && r.what.includes("m-1")),
    ).toBe(true);
    expect(rows.some((r) => r.what === "Approval requested")).toBe(true);
  });
  it("labels a rejection with its reason and does not call someone else 'You'", () => {
    const rows = auditRows(
      proposal({ sent_at: null, message_id: null, status: "rejected" }),
      events,
      [approval({ status: "rejected", decision_reason: "not this one", decided_by: "owner2" })],
      "owner1",
    );
    const r = rows.find((x) => x.what.startsWith("Rejected"));
    expect(r?.what).toContain("not this one");
    expect(r?.who).toBe("A team member");
    const named = auditRows(proposal(), events, [approval()], "me", { owner1: "Ann Lee" });
    expect(named.find((x) => x.what.startsWith("Approved version"))?.who).toBe("Ann Lee");
    expect(rows.some((x) => x.what.includes("Accepted by the provider"))).toBe(false);
  });
  it("names the person who edited a version, with that version", () => {
    const edited: TaskEvent = {
      seq: 3,
      task_id: "t2",
      type: "approval.requested",
      agent_id: null,
      data: { edited_by: "owner1", payload_digest: "fe69fa3b48d6c1b7" },
      created_at: "2026-12-01T10:00:30Z",
    };
    const row = (me: string) =>
      auditRows(proposal(), [edited], [], me).find((r) => r.what.startsWith("Edited"));
    expect(row("owner1")).toMatchObject({
      what: "Edited version fe69fa3b48d6: approval requested",
      who: "You",
    });
    expect(row("member1")?.who).toBe("A team member");
  });
  it("leaves internal step bookkeeping out of the history", () => {
    const withStep: TaskEvent[] = [
      ...events,
      {
        seq: 3,
        task_id: "t2",
        type: "step.started",
        agent_id: null,
        data: {},
        created_at: "2026-12-01T10:11:00Z",
      },
    ];
    expect(auditRows(proposal(), withStep, [], null).some((r) => r.what === "Update")).toBe(false);
  });
  it("labels unknown events without exposing the raw type", () => {
    expect(eventLabel("task.created")).toBe("Task created");
    expect(eventLabel("something.internal")).toBe("Update");
  });
});

describe("the task history filters", () => {
  it("asks the server for what the customer cares about", () => {
    expect(filterStatuses("all")).toEqual([]);
    expect(filterStatuses("active")).toContain("awaiting_approval");
    expect(filterStatuses("active")).toContain("paused");
    expect(filterStatuses("active")).not.toContain("completed");
    expect(filterStatuses("failed")).toEqual(["failed", "cancelled"]);
    expect(filterStatuses("completed")).toEqual(["completed"]);
  });
});

describe("re-reading the newest page of history", () => {
  const rows = (...ids: string[]) => ids.map((id) => task({ id }));
  const ids = (list: Task[]) => list.map((t) => t.id);

  it("keeps the older pages already loaded, without duplicates or gaps", () => {
    const held = rows("5", "4", "3", "2", "1");
    expect(ids(refreshHead(held, rows("6", "5"), 2))).toEqual(["6", "5", "4", "3", "2", "1"]);
  });

  it("drops them when the new page no longer joins up, rather than skipping tasks", () => {
    expect(ids(refreshHead(rows("2", "1"), rows("9", "8"), 2))).toEqual(["9", "8"]);
  });

  it("trusts a short page as the whole list", () => {
    expect(ids(refreshHead(rows("3", "2", "1"), rows("2"), 2))).toEqual(["2"]);
  });
});

describe("the task detail's steps and activity", () => {
  const step = (order: number, status: Step["status"]): Step => ({
    id: `s${order}`,
    step_order: order,
    title: `Step ${order}`,
    status,
    agent_id: null,
    error_code: null,
    started_at: null,
    completed_at: null,
  });
  it("orders steps and names their states without exposing step data", () => {
    expect(orderedSteps([step(2, "running"), step(1, "completed")]).map((s) => s.id)).toEqual([
      "s1",
      "s2",
    ]);
    expect(stepLabel("completed")).toBe("Done");
    expect(Object.keys(step(1, "completed"))).not.toContain("input");
  });
  it("shows the activity trail in order with plain labels and without step bookkeeping", () => {
    const ev = (seq: number, type: string): TaskEvent => ({
      seq,
      task_id: "t",
      type,
      agent_id: null,
      data: {},
      created_at: `2026-12-01T10:0${seq}:00Z`,
    });
    expect(
      activityRows([ev(3, "task.completed"), ev(1, "task.created"), ev(2, "step.started")]).map(
        (r) => r.what,
      ),
    ).toEqual(["Task created", "Completed"]);
  });
});

describe("what an agent did on its computer", () => {
  const at = (second: number) => `2027-01-01T10:00:0${second}.000000Z`;
  const did = (seq: number, data: Record<string, string>): TaskEvent => ({
    seq,
    task_id: "t",
    type: "agent.action",
    agent_id: "a",
    data,
    created_at: at(seq * 2),
  });
  const shot = (id: string, moment: TaskPicture["moment"], second: number): TaskPicture => ({
    id,
    moment,
    width: 1,
    height: 1,
    taken_at: at(second),
  });

  it("is said in plain words, with the length of a text only", () => {
    const events = [
      did(1, { do: "open", page: "example.com/search" }),
      did(2, { do: "click", x: "143", y: "326" }),
      did(3, { do: "type", characters: "7" }),
      did(4, { do: "no_picture" }),
    ];
    expect(activityRows(events).map((r) => r.what)).toEqual([
      "The agent opened example.com/search",
      "The agent clicked at 143, 326",
      "The agent typed 7 characters",
      "A picture could not be saved",
    ]);
  });

  it("has each picture where it was taken", () => {
    const events = [did(1, { do: "click", x: "1", y: "2" }), did(3, { do: "back" })];
    const rows = activityRows(events, [
      shot("p1", "asked", 1),
      shot("p2", "after", 3),
      shot("p3", "seen", 8),
    ]);
    expect(rows.map((r) => r.key)).toEqual(["p1", "1", "p2", "3", "p3"]);
    expect(rows.map((r) => r.picture ?? false)).toEqual([true, false, true, false, true]);
  });

  it("says how long pictures stay and when some or all are gone", () => {
    const kept = (pictures: TaskPicture[], missing = 0) => ({ pictures, missing, keep_days: 14 });
    const clicked = [did(1, { do: "click", x: "1", y: "2" })];
    const one = [shot("p1", "after", 3)];
    expect(picturesNote(kept(one), clicked)).toMatch(/deleted 14 days after.*included\.$/);
    expect(picturesNote(kept(one, 1), clicked)).toContain("1 more was taken");
    expect(picturesNote(kept(one, 30), clicked)).toContain("30 more were taken");
    expect(picturesNote(kept([]), clicked)).toBe("No pictures of this task are stored any more.");
    expect(picturesNote(kept([]), [did(1, { do: "open", page: "a.test/" })])).toBeNull();
  });
});

describe("the goal shown for a request", () => {
  const step = (prompt: string): Step => ({
    id: "s",
    step_order: 1,
    title: "reply",
    input: { model: { prompt } },
    status: "completed",
    agent_id: null,
    error_code: null,
    started_at: null,
    completed_at: null,
  });

  it("is the whole chat request, not its shortened title", () => {
    const chat = task({ title: "Reply: Plan", description: "", idempotency_key: "turn:1" });
    expect(goalText(chat, [step("Plan the launch and book the venue")])).toContain(
      "book the venue",
    );
    expect(goalText(chat, [])).toBe("Reply: Plan");
  });

  it("never shows another task's internal prompt", () => {
    expect(goalText(task({ idempotency_key: null }), [step("internal instructions")])).toBe(
      "Plan our launch week",
    );
  });
});

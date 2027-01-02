/** What the workspace home says about requests and approvals, worked out from the existing task and approval lists.
 * Pure, so it is easy to test. Relative imports: the unit tests resolve no aliases. */

import type { Approval, Task } from "./tasks";
import {
  STATUS_LABEL,
  failureText,
  isActive,
  isCustomerTask,
  lastChange,
  newestFirst,
} from "./task-view";

export const TASK_ROWS = 200; // the most the tasks API returns
export const APPROVAL_ROWS = 100; // what listPendingApprovals asks for

export type Request = { task: Task; label: string; active: boolean };

/** The task a part belongs to: a delegated child names its parent; a consolidation only by its key. */
const parentOf = (t: Task): string | null =>
  t.parent_task_id ?? (t.idempotency_key?.startsWith("synth:") ? t.idempotency_key.slice(6) : null);

/** The customer's requests, newest first. A request stays active while ANY part of it is unfinished: the Lead's
 * own task completes as soon as it has delegated. */
export function requests(tasks: Task[]): Request[] {
  const byId = new Map(tasks.map((t) => [t.id, t]));
  const open = new Map<string, boolean>(); // request id -> a part is waiting for approval
  for (const part of tasks) {
    if (!isActive(part.status)) continue;
    let top = part;
    for (let hops = 0; hops < 20; hops++) {
      const up = byId.get(parentOf(top) ?? "");
      if (!up) break;
      top = up;
    }
    open.set(top.id, open.get(top.id) === true || part.status === "awaiting_approval");
  }
  return tasks
    .filter(isCustomerTask)
    .sort(newestFirst)
    .map((task) => {
      const waiting = open.get(task.id);
      const label =
        waiting === true
          ? STATUS_LABEL.awaiting_approval
          : waiting === false && !isActive(task.status)
            ? "In progress"
            : STATUS_LABEL[task.status];
      return { task, label, active: waiting !== undefined };
    });
}

/** Approvals a person can still act on. The API keeps an expired one "pending" until something touches it. */
export const needsDecision = (approvals: Approval[], now: number): Approval[] =>
  approvals.filter((a) => a.status === "pending" && Date.parse(a.expires_at) > now);

export const NOTICE_DAYS = 7;

export type Notice = {
  /** one per approval and one per finished request, so a refresh never repeats one */
  key: string;
  /** of the approval or the request */
  id: string;
  kind: "approval" | "ready" | "failed";
  title: string;
  text: string;
  /** under the workspace's own address */
  path: string;
  at: string;
};

/** What the customer should hear about: actions waiting for a decision, then requests that finished or failed in
 * the last week, without the kinds this person switched off. Worked out on each read from the workspace's own tasks
 * and approvals; only what a person has seen is stored (`./notices`). */
export function notices(
  tasks: Task[],
  approvals: Approval[],
  now: number,
  off: readonly string[] = [],
): Notice[] {
  const titles = new Map(tasks.map((t) => [t.id, t.title] as const));
  const waiting: Notice[] = needsDecision(approvals, now).map((a) => ({
    key: `approval:${a.id}`,
    id: a.id,
    kind: "approval",
    title: titles.get(a.task_id) ?? "An action by one of your agents",
    text: "Needs your approval",
    path: "/approvals",
    at: a.created_at,
  }));
  const finished: Notice[] = [];
  for (const { task, active } of requests(tasks)) {
    if (active) continue;
    // the consolidation is the request's real outcome; without one, a failed part is
    const final =
      tasks.find((t) => t.idempotency_key === `synth:${task.id}`) ??
      tasks.find((t) => t.parent_task_id === task.id && t.status === "failed") ??
      task;
    if (final.status !== "completed" && final.status !== "failed") continue;
    const at = lastChange(final);
    if (now - Date.parse(at) > NOTICE_DAYS * 86_400_000) continue;
    const failed = final.status === "failed";
    if (off.includes(failed ? "failed" : "ready")) continue;
    finished.push({
      key: `${failed ? "failed" : "ready"}:${task.id}`,
      id: task.id,
      kind: failed ? "failed" : "ready",
      title: task.title,
      text: failed ? failureText(final.error_code) : "Result ready",
      path: `/tasks/${task.id}`,
      at,
    });
  }
  const newest = (a: Notice, b: Notice) => Date.parse(b.at) - Date.parse(a.at);
  return [...waiting.sort(newest), ...finished.sort(newest)];
}

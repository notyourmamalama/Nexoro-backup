/** What a customer reads about a task: labels, which tasks to show, plain failure text and the audit rows.
 * Pure (no network, no DOM) so it is easy to test. */

import type { Agent, TaskStatus } from "@/lib/api/nexoro";
import type { Approval, Step, Task, TaskEvent, TaskPicture, TaskPictures } from "@/lib/api/tasks";
import type { ReplyProposal } from "@/lib/api/reply-view";

export const STATUS_LABEL: Record<TaskStatus, string> = {
  pending: "Waiting to start",
  queued: "Queued",
  running: "Running",
  retrying: "Running (trying again)",
  awaiting_approval: "Awaiting your approval",
  paused: "Paused",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
};

/** A title in the client's own words, without the platform's prefixes for a chat reply and its consolidation. */
export const plainTitle = (title: string): string =>
  title.replace(/^(Consolidate: )?(Reply: )?/, "") || title;

export const isActive = (s: TaskStatus): boolean =>
  s !== "completed" && s !== "failed" && s !== "cancelled";

/** The agent a waiting, unassigned task was made for: a person starts it by assigning it. Null when there is none. */
export const intendedAgent = (t: Task, agents: Agent[]): Agent | null =>
  t.status === "pending" && t.agent_id === null
    ? (agents.find((a) => a.id === t.input?.intended_agent_id) ?? null)
    : null;

/** Internal plumbing a customer should not have to read: the send task behind an email proposal (its own review
 * page is where it is shown) the specialist tasks a Lead Agent delegated, and its consolidation (they appear inside their parent request). */
export function isCustomerTask(t: Task): boolean {
  if (t.parent_task_id !== null || t.origin === "delegation") return false;
  const key = t.idempotency_key ?? "";
  return !["reply:", "synth:", "delegate:", "escalate:"].some((p) => key.startsWith(p));
}

export const TASK_FILTERS = [
  ["all", "All"],
  ["active", "In progress"],
  ["awaiting_approval", "Awaiting approval"],
  ["completed", "Completed"],
  ["failed", "Failed or cancelled"],
] as const;

/** The statuses the server is asked for under a filter. None means every status. */
export function filterStatuses(filter: string): TaskStatus[] {
  if (filter === "all") return [];
  if (filter === "active")
    return ["pending", "queued", "running", "retrying", "awaiting_approval", "paused"];
  if (filter === "failed") return ["failed", "cancelled"];
  return [filter as TaskStatus];
}

/** A re-read of the newest page over what is shown: older pages already loaded stay, as long as the two still
 * join up. If they do not (more than a page of new tasks), only the new page is kept, so nothing is skipped. */
export function refreshHead(held: Task[], head: Task[], pageSize: number): Task[] {
  if (head.length < pageSize) return head;
  const joint = held.findIndex((t) => t.id === head[head.length - 1].id);
  if (joint < 0) return head;
  const fresh = new Set(head.map((t) => t.id));
  return [...head, ...held.slice(joint + 1).filter((t) => !fresh.has(t.id))];
}

export const newestFirst = (a: Task, b: Task): number =>
  Date.parse(b.created_at) - Date.parse(a.created_at);

/** What the customer asked for, in full. A chat request's title is shortened; its words are in its first step. */
export function goalText(t: Task, steps: Step[]): string {
  const said = t.idempotency_key?.startsWith("turn:") ? orderedSteps(steps)[0]?.input : undefined;
  const prompt = said?.model?.prompt;
  return typeof prompt === "string" && prompt ? prompt : t.description || t.title;
}

/** When the task last changed, or finished. */
export const lastChange = (t: Task): string => t.completed_at ?? t.updated_at;

const FAILURE_TEXT: Record<string, string> = {
  approval_rejected: "A person rejected the action, so nothing was done.",
  approval_expired: "The approval was not given in time, so nothing was done.",
  provider_unavailable: "An outside service did not answer. Nothing was changed.",
  rate_limited: "An outside service asked us to slow down. Nothing was changed.",
  send_not_permitted: "Sending is switched off for this mailbox, so nothing was sent.",
  pause_expired: "It was paused and nobody let it continue in time, so it was stopped.",
  computer_session_lost: "The agent's computer was lost while it was paused, so it was stopped.",
  session_time_limit:
    "The agent may use a computer for 25 minutes per task, waiting included. That time was over, so it was stopped.",
  agent_stopped: "Nexoro staff stopped this agent, so the task ended.",
  tenant_suspended: "Nexoro staff paused this workspace, so the task ended.",
  execution_stopped: "Nexoro staff stopped all work for now, so the task ended.",
  outcome_unknown:
    "We could not confirm whether it went through. Please check before trying again.",
};
/** A plain sentence for a failure: never the raw internal message. */
export function failureText(code: string | null): string {
  return (
    (code && FAILURE_TEXT[code]) ||
    "The task could not be completed. Nothing further will happen on its own."
  );
}

const EVENT_LABEL: Record<string, string> = {
  "task.created": "Task created",
  "task.assigned": "Assigned to an agent",
  "task.queued": "Queued",
  "task.started": "Started",
  "task.completed": "Completed",
  "task.failed": "Failed",
  "task.retrying": "Trying again",
  "task.cancelled": "Cancelled",
  "task.delegated": "Work handed to a specialist",
  "task.awaiting_approval": "Waiting for approval",
  "approval.requested": "Approval requested",
  "approval.approved": "Approved by a person",
  "approval.rejected": "Rejected by a person",
  "approval.consumed": "Approval used for the action",
  "approval.expired": "Approval expired",
  "approval.revoked": "Approval withdrawn",
  "task.paused": "Paused by a person",
  "task.resumed": "Continued by a person",
  "control.taken": "A person took control of the computer",
  "control.action": "A person used the computer",
  "control.returned": "The person gave the computer back",
  "agent.action": "The agent worked in the browser",
  "pictures.deleted": "An owner deleted this task's pictures",
};
export const eventLabel = (type: string): string => EVENT_LABEL[type] ?? "Update";

/** Email proposals that belong to a task: made from it or sent by it, and every revision of those (a revision's origin
 * is its predecessor's send task, so the chain is followed until nothing new is found). */
export function relatedProposals(taskId: string, proposals: ReplyProposal[]): ReplyProposal[] {
  const found = new Map<string, ReplyProposal>();
  let frontier = new Set([taskId]);
  while (frontier.size > 0) {
    const next = new Set<string>();
    for (const p of proposals) {
      if (found.has(p.id)) continue;
      if (
        frontier.has(p.origin_task_id) ||
        (p.send_task_id !== null && frontier.has(p.send_task_id))
      ) {
        found.set(p.id, p);
        if (p.send_task_id !== null) next.add(p.send_task_id);
      }
    }
    frontier = next;
  }
  return proposals.filter((p) => found.has(p.id));
}

export type AuditRow = { when: string; what: string; who: string | null };

/** The audit history a customer reads for one proposal: the task's approval and lifecycle events, in order,
 * plus the decision itself (who, when, which version) and the provider outcome. `me` names the viewer's own actions. */
export function auditRows(
  proposal: ReplyProposal,
  events: TaskEvent[],
  approvals: Approval[],
  me: string | null,
  names: Record<string, string> = {},
): AuditRow[] {
  const person = (id: string | null) =>
    id === null ? null : id === me ? "You" : (names[id] ?? "A team member");
  const rows: AuditRow[] = events
    .filter((e) => !e.type.startsWith("step.")) // internal step bookkeeping is not history a customer reads
    .map((e) => {
      // a version a person wrote names that person; one the agent wrote carries no ``edited_by``
      const editor = e.type === "approval.requested" ? (e.data.edited_by ?? null) : null;
      return {
        when: e.created_at,
        what: editor
          ? `Edited version ${e.data.payload_digest.slice(0, 12)}: approval requested`
          : eventLabel(e.type),
        who: person(editor),
      };
    });
  for (const a of approvals) {
    if (a.decided_at)
      rows.push({
        when: a.decided_at,
        what: `${a.status === "rejected" ? "Rejected" : "Approved"} version ${a.payload_digest.slice(0, 12)}${a.decision_reason ? `: ${a.decision_reason}` : ""}`,
        who: person(a.decided_by),
      });
  }
  if (proposal.sent_at)
    rows.push({
      when: proposal.sent_at,
      what: `Accepted by the provider${proposal.message_id ? ` (message ${proposal.message_id})` : ""}`,
      who: null,
    });
  return rows.sort((x, y) => Date.parse(x.when) - Date.parse(y.when));
}

const STEP_LABEL: Record<Step["status"], string> = {
  pending: "Waiting",
  running: "Running",
  completed: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
  awaiting_approval: "Awaiting approval",
};
export const stepLabel = (s: Step["status"]): string => STEP_LABEL[s] ?? "Update";

/** The steps a task went through, in order (titles and states only: a step's input and output stay internal). */
export const orderedSteps = (steps: Step[]): Step[] =>
  [...steps].sort((a, b) => a.step_order - b.step_order);

/** What the agent or a person did on its computer, as recorded: the length of a text, never the text. */
function whatHappened({ type, data }: TaskEvent): string {
  if (type === "agent.action") {
    const on = data.page ? ` on ${data.page}` : "";
    if (data.do === "click") return `The agent clicked at ${data.x}, ${data.y}`;
    if (data.do === "type") return `The agent typed ${data.characters} characters`;
    if (data.do === "fill") return `The agent typed ${data.characters} characters${on}`;
    if (data.do === "press") return `The agent clicked something${on}`;
    if (data.do === "open") return `The agent opened ${data.page ?? "a page"}`;
    if (data.do === "back") return `The agent went back to ${data.page ?? "the page before"}`;
    if (data.do === "no_picture") return "A picture could not be saved";
  }
  if (type === "control.action") {
    if (data.do === "click") return `A person clicked at ${data.x}, ${data.y}`;
    if (data.do === "type") return `A person typed ${data.characters} characters`;
    if (data.do === "key") return `A person pressed ${data.key}`;
    if (data.do === "scroll") return `A person scrolled ${data.direction}`;
  }
  return eventLabel(type);
}

const PICTURE_LABEL: Record<TaskPicture["moment"], string> = {
  asked: "The screen a person was asked about",
  after: "The screen afterwards",
  seen: "The last screen the agent saw",
};
type ActivityRow = { key: string; when: string; what: string; picture?: true };

/** A task's own activity trail for the customer: events in order, internal steps left out, each picture where it
 * was taken. */
export function activityRows(events: TaskEvent[], pictures: TaskPicture[] = []): ActivityRow[] {
  const rows: ActivityRow[] = events
    .filter((e) => !e.type.startsWith("step."))
    .sort((a, b) => a.seq - b.seq)
    .map((e) => ({ key: String(e.seq), when: e.created_at, what: whatHappened(e) }));
  for (const p of pictures) {
    const next = rows.findIndex((r) => Date.parse(r.when) > Date.parse(p.taken_at));
    rows.splice(next < 0 ? rows.length : next, 0, {
      key: p.id,
      when: p.taken_at,
      what: PICTURE_LABEL[p.moment],
      picture: true,
    });
  }
  return rows;
}

/** What to know about a task's pictures: how long they stay, and that some or all are gone. */
export function picturesNote(kept: TaskPictures, events: TaskEvent[]): string | null {
  const { pictures, missing, keep_days } = kept;
  if (pictures.length === 0) {
    const changed = events.some(
      (e) => e.type === "agent.action" && (e.data.do === "click" || e.data.do === "type"),
    );
    return changed ? "No pictures of this task are stored any more." : null;
  }
  const gone =
    missing === 0
      ? ""
      : missing === 1
        ? " 1 more was taken and is no longer stored."
        : ` ${missing} more were taken and are no longer stored.`;
  return `Pictures are deleted ${keep_days} days after they were taken. They show the screen as it was, private text included.${gone}`;
}

/** The approval inbox: what is waiting, what it would do, and what was decided. No fetching here, so each state can
 * be rendered in a test. The server enforces every rule again; this only shows them. */

import Link from "next/link";
import { useState } from "react";

import type { Connection } from "../lib/api/agents";
import { approvalGate, computerAction, decisionState } from "../lib/api/approval-view";
import { readableEmail } from "../lib/api/email";
import type { Agent, Membership } from "../lib/api/nexoro";
import type { ReplyProposal } from "../lib/api/reply-view";
import type { Approval, Task } from "../lib/api/tasks";
import type { Part } from "./dashboard-view";
import { LoadError } from "./load-error";
import { ScreenReview } from "./screen-review";

export type Inbox = {
  pending: Approval[];
  /** the newest approval records of any state */
  recent: Approval[];
  replies: ReplyProposal[];
  agents: Agent[];
  tasks: Task[];
  connections: Connection[];
  viewer: { userId: string; role: Membership["role"] | null };
  /** the people's own names, by user id */
  names: Record<string, string>;
  now: number;
};
export type Notice = { kind: "ok" | "error"; text: string };
export type LoadScreen = (a: Approval) => Promise<Blob>;
export type Decide = (a: Approval, decision: "approve" | "reject", reason: string | null) => void;

const quiet = "text-xs text-neutral-500";
const taskTitle = (inbox: Inbox, id: string) =>
  inbox.tasks.find((t) => t.id === id)?.title ?? "Open the task";

function Card({
  approval,
  inbox,
  tenantId,
  busy,
  onDecide,
  onScreen,
}: {
  approval: Approval;
  inbox: Inbox;
  tenantId: string;
  busy: boolean;
  onDecide: Decide;
  onScreen: LoadScreen;
}) {
  const [reason, setReason] = useState("");
  const [screenShown, setScreenShown] = useState(false);
  // An email has its own review page (the message it answers, edits, thread changes): decide it there.
  const reply = inbox.replies.find((r) => r.approval_id === approval.id);
  const email = reply ? null : readableEmail(approval.tool_id, approval.payload);
  const action = computerAction(approval);
  const gate = approvalGate(approval, inbox.viewer, inbox.now, screenShown);
  const agent = inbox.agents.find((a) => a.id === approval.agent_id)?.name ?? "An agent";
  const account = inbox.connections.find((c) => c.id === approval.connection_id);
  const send = (decision: "approve" | "reject") =>
    onDecide(approval, decision, reason.trim() || null);

  return (
    <li className="flex flex-col gap-2 rounded-lg border border-neutral-300 p-4 text-sm dark:border-neutral-700">
      <p className="font-medium">
        {reply
          ? `Email: ${reply.subject}`
          : email
            ? `Email from ${agent}: ${email.subject}`
            : action
              ? `${agent} wants to ${action.kind === "click" ? "click on its screen" : "type on its screen"}`
              : `${agent} wants to use ${approval.tool_id}`}
      </p>
      <p className={quiet}>
        {decisionState(approval, inbox.now)} · for{" "}
        <Link href={`/app/${tenantId}/tasks/${approval.task_id}`} className="underline">
          {taskTitle(inbox, approval.task_id)}
        </Link>{" "}
        · account: {account ? `${account.label} (${account.connector_id})` : "not found"}
        {account && account.status !== "active" ? `, ${account.status}` : ""}
      </p>
      <p className={quiet}>
        Asked {new Date(approval.created_at).toLocaleString()} · expires{" "}
        {new Date(approval.expires_at).toLocaleString()}
      </p>
      {reply ? (
        <Link href={`/app/${tenantId}/replies/${reply.id}`} className="underline">
          {inbox.viewer.role === "owner" ? "Review or edit" : "View"} the message to{" "}
          {reply.recipient}
        </Link>
      ) : (
        <>
          <pre
            aria-label="Exactly what will run"
            className="max-h-64 overflow-auto rounded-md bg-neutral-100 p-3 text-xs whitespace-pre-wrap break-words dark:bg-neutral-900"
          >
            {email
              ? `To: ${email.to}\nSubject: ${email.subject}\n\n${email.text}`
              : action
                ? action.kind === "click"
                  ? `Click once at ${action.x}, ${action.y} (the red circle on the screen below)`
                  : `Type this into the field that is selected on the screen below:\n\n${action.text}`
                : JSON.stringify(approval.payload, null, 2)}
          </pre>
          {action && gate.reject ? (
            <ScreenReview
              action={action}
              load={() => onScreen(approval)}
              onShown={setScreenShown}
            />
          ) : null}
          {gate.note ? <p className="text-amber-700 dark:text-amber-400">{gate.note}</p> : null}
          {gate.reject ? (
            <>
              <p className={quiet}>
                This action cannot be edited. To change it, reject it and{" "}
                {email ? "write it" : "ask your agent"} again.
              </p>
              <div className="flex flex-wrap gap-2">
                <input
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  maxLength={200}
                  placeholder="Reason (optional)"
                  aria-label="Reason (optional)"
                  className="w-full rounded-md border border-neutral-300 bg-transparent px-3 py-1 dark:border-neutral-700"
                />
                <button
                  type="button"
                  disabled={busy || !gate.approve}
                  onClick={() => send("approve")}
                  className="rounded-md bg-neutral-900 px-4 py-1 text-white disabled:opacity-50 dark:bg-neutral-100 dark:text-neutral-900"
                >
                  Approve
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => send("reject")}
                  className="rounded-md border border-neutral-400 px-4 py-1 disabled:opacity-50"
                >
                  Reject
                </button>
              </div>
            </>
          ) : null}
        </>
      )}
    </li>
  );
}

export function ApprovalsView({
  tenantId,
  data,
  busy,
  notice,
  onDecide,
  onScreen,
}: {
  tenantId: string;
  data: Part<Inbox>;
  busy: boolean;
  notice: Notice | null;
  onDecide: Decide;
  onScreen: LoadScreen;
}) {
  const message = notice ? (
    <p
      role={notice.kind === "error" ? "alert" : "status"}
      className={
        notice.kind === "error"
          ? "text-sm text-red-700 dark:text-red-400"
          : "text-sm text-green-700 dark:text-green-400"
      }
    >
      {notice.text}
    </p>
  ) : null;
  if (data.state === "loading") return <p className="text-sm text-neutral-500">Loading…</p>;
  if (data.state === "error") return <LoadError message={data.message} />;
  const inbox = data.data;
  const decided = inbox.recent.filter((a) => a.status !== "pending").slice(0, 10);
  return (
    <>
      {message}
      <section aria-labelledby="waiting" className="flex flex-col gap-3">
        <h2 id="waiting" className="font-medium">
          Waiting
        </h2>
        {inbox.pending.length === 0 ? (
          <p className="text-sm text-neutral-500">
            Nothing is waiting for approval. When an agent needs your yes, it asks here.
          </p>
        ) : (
          <ul className="flex flex-col gap-3">
            {inbox.pending.map((a) => (
              <Card
                key={a.id}
                approval={a}
                inbox={inbox}
                tenantId={tenantId}
                busy={busy}
                onDecide={onDecide}
                onScreen={onScreen}
              />
            ))}
          </ul>
        )}
      </section>
      <section aria-labelledby="decided" className="flex flex-col gap-2">
        <h2 id="decided" className="font-medium">
          Recently decided
        </h2>
        {decided.length === 0 ? (
          <p className="text-sm text-neutral-500">No decisions yet.</p>
        ) : (
          <ul className="flex flex-col gap-2 text-sm">
            {decided.map((a) => (
              <li key={a.id} className="flex flex-col">
                <Link href={`/app/${tenantId}/tasks/${a.task_id}`} className="underline">
                  {taskTitle(inbox, a.task_id)}
                </Link>
                <span className={quiet}>
                  {decisionState(a, inbox.now)}
                  {a.decided_at
                    ? ` · by ${a.decided_by === inbox.viewer.userId ? "you" : ((a.decided_by && inbox.names[a.decided_by]) ?? "another owner")} ${new Date(a.decided_at).toLocaleString()}`
                    : ""}
                  {a.decision_reason ? ` · ${a.decision_reason}` : ""}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  );
}

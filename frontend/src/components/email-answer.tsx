"use client";

import { useState, type FormEvent } from "react";

import { TurnProgress } from "@/components/turn-progress";
import { useGuard } from "@/components/use-guard";
import { listAgentTools, listChannelAgents, listChannels } from "@/lib/api/agents-api";
import { ApiError } from "@/lib/api/client";
import { emailError, emailTask, mailbox, senders, type Mailbox } from "@/lib/api/email";
import { listAgents } from "@/lib/api/nexoro";
import { createTask } from "@/lib/api/tasks";
import { plainAnswer } from "@/lib/answer";

const field =
  "w-full rounded-md border border-neutral-300 bg-transparent px-3 py-2 dark:border-neutral-700";

/** "Email this" under a finished answer. The person picks the recipient and checks the text; submitting only asks for
 * approval, and the email leaves after an owner approves it. */
export function EmailAnswer({
  tenantId,
  conversationId,
  answer,
}: {
  tenantId: string;
  conversationId: string;
  answer: string;
}) {
  const { signedOut, explain } = useGuard();
  const [open, setOpen] = useState(false);
  const [boxes, setBoxes] = useState<Mailbox[] | null>(null);
  const [from, setFrom] = useState(0);
  const [to, setTo] = useState("");
  const [subject, setSubject] = useState("");
  const [text, setText] = useState(() => plainAnswer(answer));
  // One key for this form: pressing twice, or again after a lost reply, can never make two emails.
  const [key] = useState(() => crypto.randomUUID());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [taskId, setTaskId] = useState<string | null>(null);

  async function show() {
    setOpen(true);
    setError(null);
    try {
      const [agents, channels] = await Promise.all([listAgents(tenantId), listChannels(tenantId)]);
      // Not each agent's full profile: on a distant database that takes over ten seconds.
      const found = await Promise.all(
        channels.map(async (c) => {
          const able = senders(c, await listChannelAgents(tenantId, c.id), agents);
          return Promise.all(
            able.map(async (a) => mailbox(a, c, await listAgentTools(tenantId, a.id))),
          );
        }),
      );
      setBoxes(found.flat().filter((b) => b !== null));
    } catch (e) {
      setError(explain(e, "Could not load the mailboxes."));
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    const box = boxes?.[from];
    if (!box) return;
    const draft = { to, subject, text };
    const problem = emailError(draft);
    setError(problem);
    if (problem) return;
    setBusy(true);
    try {
      setTaskId((await createTask(tenantId, emailTask(box, draft, conversationId, key))).id);
    } catch (e) {
      setError(
        e instanceof ApiError && e.status === 409
          ? "An earlier version of this email was already submitted. Look for it in Approvals."
          : explain(e, "Could not submit the email. Please try again."),
      );
    } finally {
      setBusy(false);
    }
  }

  if (taskId)
    return (
      <div className="flex flex-col gap-1">
        <p className="text-sm">Email to {to.trim()}</p>
        <TurnProgress tenantId={tenantId} taskId={taskId} onSignedOut={signedOut} />
      </div>
    );
  if (!open)
    return (
      <button type="button" onClick={show} className="self-start text-sm underline">
        Email this
      </button>
    );
  return (
    <form
      onSubmit={submit}
      aria-label="Email this answer"
      className="flex flex-col gap-2 rounded-lg border border-neutral-300 p-3 text-sm dark:border-neutral-700"
    >
      {!boxes && !error ? <p className="text-neutral-500">Loading…</p> : null}
      {boxes?.length === 0 ? (
        <p>
          No agent can send email yet. An agent needs a mailbox, a skill that sends email, and
          sending switched on.
        </p>
      ) : null}
      {boxes && boxes.length > 0 ? (
        <>
          <label>
            From
            <select
              value={from}
              onChange={(e) => setFrom(Number(e.target.value))}
              className={field}
            >
              {boxes.map((b, i) => (
                <option key={`${b.agentId}:${b.address}`} value={i}>
                  {b.agentName} ({b.address})
                </option>
              ))}
            </select>
          </label>
          <label>
            To
            <input
              type="email"
              required
              value={to}
              onChange={(e) => setTo(e.target.value)}
              className={field}
            />
          </label>
          <label>
            Subject
            <input
              required
              maxLength={190}
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
              className={field}
            />
          </label>
          <label>
            Message
            <textarea
              required
              rows={8}
              value={text}
              onChange={(e) => setText(e.target.value)}
              className={field}
            />
          </label>
          <p className="text-xs text-neutral-500">
            Nothing is sent yet. An owner must approve this exact email first.
          </p>
        </>
      ) : null}
      {error ? (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {error}
        </p>
      ) : null}
      <div className="flex gap-2">
        {boxes && boxes.length > 0 ? (
          <button
            type="submit"
            disabled={busy}
            className="rounded-md bg-neutral-900 px-4 py-1 text-white disabled:opacity-50 dark:bg-neutral-100 dark:text-neutral-900"
          >
            Ask for approval
          </button>
        ) : null}
        <button
          type="button"
          onClick={() => setOpen(false)}
          className="rounded-md border border-neutral-400 px-4 py-1"
        >
          Close
        </button>
      </div>
    </form>
  );
}

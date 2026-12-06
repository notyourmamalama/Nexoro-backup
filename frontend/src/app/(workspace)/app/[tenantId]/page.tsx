"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { Suspense, useEffect, useState, type FormEvent } from "react";

import { TeamPanel } from "@/components/agent-team";
import { Dashboard } from "@/components/dashboard";
import { useGuard } from "@/components/use-guard";
import {
  createConversation,
  listAgents,
  listConversations,
  sendTurn,
  type Agent,
  type Conversation,
} from "@/lib/api/nexoro";
import { signOutAndLeave } from "@/lib/auth/session";

const SUGGESTIONS = [
  "Plan our launch week for the new product.",
  "Draft three social posts announcing our spring offer.",
];

/** The workspace: your team, your conversations, and a box to give the Lead Agent a new task. */
function Workspace() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const router = useRouter();
  const { explain } = useGuard();
  const [agents, setAgents] = useState<Agent[] | null>(null);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([listAgents(tenantId), listConversations(tenantId)])
      .then(([a, c]) => {
        setAgents(a);
        setConversations(c);
      })
      .catch((e: unknown) => setError(explain(e, "Could not load this workspace.")));
  }, [tenantId, explain]);

  const lead = agents?.find((a) => a.coordinator && a.enabled);

  async function open() {
    if (!lead) return;
    setBusy(true);
    setError(null);
    try {
      const conversation = await createConversation(tenantId, lead.id, "New conversation");
      router.push(`/app/${tenantId}/chat/${conversation.id}`);
    } catch (e) {
      setError(explain(e, "Could not open a conversation. Please try again."));
    } finally {
      setBusy(false); // Next keeps this page when it is left: without this, Back finds the buttons stuck
    }
  }

  async function start(event: FormEvent) {
    event.preventDefault();
    const content = text.trim();
    if (!content || !lead) return;
    setBusy(true);
    setError(null);
    try {
      const conversation = await createConversation(tenantId, lead.id, content.slice(0, 60));
      const turn = await sendTurn(tenantId, conversation.id, content, crypto.randomUUID());
      setText(""); // sent: a kept page must not offer it again
      router.push(
        `/app/${tenantId}/chat/${conversation.id}${turn.task_id ? `?task=${turn.task_id}` : ""}`,
      );
    } catch (e) {
      setError(explain(e, "Could not send that. Please try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-8 px-4 py-10">
      <header className="flex items-center justify-between">
        <h1 className="text-2xl font-semibold tracking-tight">Your workspace</h1>
        <button
          type="button"
          onClick={signOutAndLeave}
          className="text-sm text-neutral-600 underline dark:text-neutral-400"
        >
          Sign out
        </button>
      </header>

      {error ? (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {error}
        </p>
      ) : null}

      <section aria-labelledby="ask">
        <h2 id="ask" className="mb-2 font-medium">
          Ask your Lead Agent
        </h2>
        <form onSubmit={start} className="flex flex-col gap-2">
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            rows={3}
            maxLength={4000}
            placeholder="What do you need done?"
            aria-label="What do you need done?"
            className="rounded-md border border-neutral-300 bg-transparent px-3 py-2 dark:border-neutral-700"
          />
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="submit"
              disabled={busy || !lead || !text.trim()}
              className="rounded-md bg-neutral-900 px-4 py-2 text-white disabled:opacity-50 dark:bg-neutral-100 dark:text-neutral-900"
            >
              {busy ? "Sending…" : "Send to the Lead Agent"}
            </button>
            <button
              type="button"
              onClick={open}
              disabled={busy || !lead}
              className="rounded-md border border-neutral-400 px-4 py-2 disabled:opacity-50"
            >
              Open a conversation (to attach documents)
            </button>
            {SUGGESTIONS.map((s) => (
              <button
                key={s}
                type="button"
                onClick={() => setText(s)}
                className="rounded-full border border-neutral-300 px-3 py-1 text-xs dark:border-neutral-700"
              >
                {s}
              </button>
            ))}
          </div>
          {agents && !lead ? (
            <p className="text-sm text-amber-700">
              No Lead Agent is set up for this workspace yet.
            </p>
          ) : null}
        </form>
      </section>

      <Dashboard key={tenantId} tenantId={tenantId} />

      <section aria-labelledby="team">
        <h2 id="team" className="mb-2 font-medium">
          Your team
        </h2>
        {agents === null ? (
          <p className="text-sm text-neutral-500">Loading…</p>
        ) : (
          <>
            <TeamPanel tenantId={tenantId} agents={agents} />
            <Link href={`/app/${tenantId}/team`} className="mt-2 inline-block text-sm underline">
              Open the team page
            </Link>
            <Link
              href={`/app/${tenantId}/tasks`}
              className="mt-2 ml-4 inline-block text-sm underline"
            >
              Task history
            </Link>
            <Link
              href={`/app/${tenantId}/replies`}
              className="mt-2 ml-4 inline-block text-sm underline"
            >
              Replies to review
            </Link>
          </>
        )}
      </section>

      <section aria-labelledby="convos">
        <h2 id="convos" className="mb-2 font-medium">
          Recent conversations
        </h2>
        {conversations.length === 0 ? (
          <p className="text-sm text-neutral-500">Nothing yet. Ask the Lead Agent above.</p>
        ) : (
          <ul className="flex flex-col gap-1">
            {conversations.map((c) => (
              <li key={c.id}>
                <Link
                  href={`/app/${tenantId}/chat/${c.id}`}
                  className="block rounded-md px-3 py-2 text-sm hover:bg-neutral-100 dark:hover:bg-neutral-900"
                >
                  {c.title ?? "Conversation"}
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>
    </main>
  );
}

export default function WorkspacePage() {
  return (
    <Suspense fallback={<p className="p-8 text-neutral-500">Loading your workspace…</p>}>
      <Workspace />
    </Suspense>
  );
}

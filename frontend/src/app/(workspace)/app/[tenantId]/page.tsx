"use client";

import Link from "next/link";
import { useCallback } from "react";

import { AskLead } from "@/components/ask-lead";
import { TaskLists } from "@/components/dashboard-view";
import { FirstSteps } from "@/components/first-steps";
import { useOffice, usePoll } from "@/components/office-provider";
import { Workforce } from "@/components/workforce";
import { chatName, listChats } from "@/lib/api/chats";
import { officeStatus } from "@/lib/api/office";

/** One sentence on how the office stands. */
function Standing() {
  const { tenantId, agents, tasks, waiting } = useOffice();
  if (agents.state !== "ok" || tasks.state !== "ok") return null;
  const working = agents.data.filter((a) => officeStatus(a, tasks.data).live).length;
  return (
    <p className="text-sm text-(--muted)" aria-live="polite">
      {working === 0
        ? "No work is running right now."
        : working === 1
          ? "One agent is working."
          : `${working} agents are working.`}{" "}
      {waiting ? (
        <Link
          href={`/app/${tenantId}/approvals`}
          className="text-(--wait) underline underline-offset-4"
        >
          {waiting === 1
            ? "One action needs your approval."
            : `${waiting} actions need your approval.`}
        </Link>
      ) : null}
    </p>
  );
}

/** The client's office: the workforce first, then a place to give it work, then what it has been doing. */
export default function OverviewPage() {
  const { tenantId, tasks } = useOffice();
  const load = useCallback(() => listChats(tenantId, { limit: 5 }), [tenantId]);
  const conversations = usePoll(load, "Could not load your chats.", 30_000);
  const none = conversations.state === "ok" && conversations.data.length === 0;

  return (
    <main className="arrive mx-auto flex w-full max-w-6xl flex-1 flex-col gap-12 px-4 pt-8 pb-4 sm:px-8">
      <header className="flex flex-col gap-1 text-center">
        <h1 className="text-2xl font-semibold tracking-tight">Your AI office</h1>
        <Standing />
      </header>

      <FirstSteps conversations={conversations} />

      <section aria-label="AI workforce" className="flex-1">
        <Workforce />
      </section>

      <AskLead suggest={none} />

      <div className="reveal grid gap-10 border-t border-(--line) pt-10 pb-6 md:grid-cols-3">
        <TaskLists tenantId={tenantId} tasks={tasks} />
        <section aria-labelledby="convos">
          <h2 id="convos" className="mb-2 font-medium">
            Chats
          </h2>
          {conversations.state === "loading" ? (
            <p className="text-sm text-neutral-500">Loading…</p>
          ) : conversations.state === "error" ? (
            <p role="alert" className="text-sm text-red-700 dark:text-red-400">
              {conversations.message}
            </p>
          ) : none ? (
            <p className="text-sm text-neutral-500">Nothing yet. Ask the Lead Agent.</p>
          ) : (
            <ul className="flex flex-col gap-1">
              {conversations.data.map((c) => (
                <li key={c.id}>
                  <Link
                    href={`/app/${tenantId}/chat/${c.id}`}
                    className="block truncate rounded-md px-3 py-2 text-sm hover:bg-neutral-100 dark:hover:bg-neutral-900"
                  >
                    {chatName(c)}
                  </Link>
                </li>
              ))}
              <li>
                <Link
                  href={`/app/${tenantId}/chats`}
                  className="block px-3 py-2 text-sm text-(--accent) underline-offset-2 hover:underline"
                >
                  All chats
                </Link>
              </li>
            </ul>
          )}
        </section>
      </div>
    </main>
  );
}

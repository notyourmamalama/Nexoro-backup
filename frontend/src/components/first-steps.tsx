"use client";

import Link from "next/link";
import { useCallback, useSyncExternalStore } from "react";

import { ASK_BOX } from "@/components/ask-lead";
import type { Part } from "@/components/dashboard-view";
import { Icon } from "@/components/icon";
import { useOffice, usePoll } from "@/components/office-provider";
import {
  firstSteps,
  isHidden,
  onHiddenChange,
  readFacts,
  setHidden,
  type StepLine,
} from "@/lib/api/first-steps";
import type { Agent, Conversation } from "@/lib/api/nexoro";

const STATE = { done: "Done", open: "To do", waiting: "Waiting for Nexoro" };

function Line({ tenantId, line }: { tenantId: string; line: StepLine }) {
  const link = "text-left text-(--accent) underline-offset-4 hover:underline";
  return (
    <li className="flex gap-3 py-2 text-sm">
      <span
        aria-hidden
        className={`mt-0.5 grid size-5 shrink-0 place-items-center rounded-full border text-xs ${
          line.state === "done"
            ? "border-(--accent) bg-(--accent) text-white"
            : "border-(--line) text-transparent"
        }`}
      >
        ✓
      </span>
      <span className="min-w-0">
        {line.state !== "open" ? (
          <span className={line.state === "done" ? "text-(--muted)" : ""}>{line.label}</span>
        ) : line.path ? (
          <Link href={`/app/${tenantId}${line.path}`} className={link}>
            {line.label}
          </Link>
        ) : (
          <button
            type="button"
            onClick={() => document.getElementById(ASK_BOX)?.focus()}
            className={`cursor-pointer ${link}`}
          >
            {line.label}
          </button>
        )}
        <span className="sr-only"> ({STATE[line.state]})</span>
        {line.state !== "done" ? (
          <span className="block text-xs text-(--muted)">{line.hint}</span>
        ) : null}
      </span>
    </li>
  );
}

function Card({
  userId,
  agents,
  conversations,
}: {
  userId: string;
  agents: Agent[];
  conversations: Conversation[];
}) {
  const { tenantId, name, waiting } = useOffice();
  const load = useCallback(() => readFacts(tenantId, agents), [tenantId, agents]);
  const facts = usePoll(load, "", 30_000, { keep: true });
  if (facts.state !== "ok") return null;
  const { lines, done, total, finished } = firstSteps(
    name,
    conversations,
    waiting ?? 0,
    facts.data,
  );
  return (
    <section
      aria-labelledby="first-steps"
      className="mx-auto w-full max-w-2xl rounded-2xl border border-(--line) bg-(--surface) p-5 shadow-(--lift)"
    >
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 id="first-steps" className="font-medium">
            {finished ? "You are ready" : "First steps"}
          </h2>
          <p className="text-sm text-(--muted)" aria-live="polite">
            {finished
              ? "Your office is set up. Ask the Lead Agent for anything you need."
              : `${done} of ${total} done`}
          </p>
        </div>
        <button
          type="button"
          onClick={() => setHidden(tenantId, userId, true)}
          aria-label="Hide first steps"
          title="Hide. Settings can show it again."
          className="grid size-9 shrink-0 cursor-pointer place-items-center rounded-lg text-(--muted) hover:text-(--ink)"
        >
          <Icon name="close" className="size-4" />
        </button>
      </div>
      {finished ? null : (
        <ul className="mt-2">
          {lines.map((line) => (
            <Line key={line.id} tenantId={tenantId} line={line} />
          ))}
        </ul>
      )}
    </section>
  );
}

/** For owners, until they hide it. Nothing is read while it is not shown. */
export function FirstSteps({ conversations }: { conversations: Part<Conversation[]> }) {
  const { tenantId, me, agents } = useOffice();
  const userId = me?.user_id ?? "";
  const hidden = useSyncExternalStore(
    onHiddenChange,
    () => isHidden(tenantId, userId),
    () => true,
  );
  const owner = me?.memberships.find((m) => m.tenant_id === tenantId)?.role === "owner";
  if (!owner || hidden || agents.state !== "ok" || conversations.state !== "ok") return null;
  return <Card userId={userId} agents={agents.data} conversations={conversations.data} />;
}

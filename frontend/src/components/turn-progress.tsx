"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { AnswerText } from "@/components/answer-text";
import { SignedOutError } from "@/lib/api/client";
import {
  getProgress,
  getResult,
  isFinished,
  PHASE_TEXT,
  type TaskProgress,
  type TaskResult,
} from "@/lib/api/nexoro";
import { failureText } from "@/lib/api/task-view";
import { buildTimeline, needsApproval, type StepState } from "@/lib/api/timeline";

const POLL_MS = 1500;

const DOT: Record<StepState, string> = {
  done: "bg-emerald-500 border-emerald-500",
  active: "bg-amber-400 border-amber-400 animate-pulse",
  waiting: "bg-transparent border-neutral-400",
  failed: "bg-red-500 border-red-500",
};

/** Follows ONE task: its timeline while it runs, then the team's report when it has finished. */
export function TurnProgress({
  tenantId,
  taskId,
  onFinished,
  onSignedOut,
}: {
  tenantId: string;
  taskId: string;
  onFinished?: () => void;
  onSignedOut: () => void;
}) {
  const [progress, setProgress] = useState<TaskProgress | null>(null);
  const [result, setResult] = useState<TaskResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const finished = useRef(onFinished);
  const signedOut = useRef(onSignedOut);
  useEffect(() => {
    finished.current = onFinished;
    signedOut.current = onSignedOut;
  });

  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      try {
        const next = await getProgress(tenantId, taskId);
        if (stop) return;
        setProgress(next);
        setError(null);
        if (isFinished(next.phase)) {
          const done = await getResult(tenantId, taskId);
          if (stop) return;
          setResult(done);
          finished.current?.();
          return;
        }
      } catch (e) {
        if (stop) return;
        if (e instanceof SignedOutError) return signedOut.current();
        setError("Lost contact with the server; retrying…");
      }
      timer = setTimeout(tick, POLL_MS);
    };
    void tick();
    return () => {
      stop = true;
      if (timer) clearTimeout(timer);
    };
  }, [tenantId, taskId]);

  if (!progress) {
    return <p className="text-sm text-neutral-500">{error ?? "Starting…"}</p>;
  }
  const steps = buildTimeline(progress);
  return (
    <section
      aria-label="Task progress"
      className="rounded-lg border border-neutral-300 p-3 text-sm dark:border-neutral-700"
      data-phase={progress.phase}
    >
      <p className="mb-2 font-medium">{PHASE_TEXT[progress.phase]}</p>
      <ol className="flex flex-col gap-2">
        {steps.map((s) => (
          <li key={s.key} className="flex items-start gap-2" data-step-state={s.state}>
            <span
              aria-hidden
              className={`mt-1 h-3 w-3 shrink-0 rounded-full border ${DOT[s.state]}`}
            />
            <span>
              {s.label}
              {s.detail ? <span className="block text-xs text-neutral-500">{s.detail}</span> : null}
              <span className="sr-only"> — {s.state}</span>
            </span>
          </li>
        ))}
      </ol>
      {error ? <p className="mt-2 text-xs text-amber-600">{error}</p> : null}
      {needsApproval(progress) ? (
        <p role="status" className="mt-2 text-amber-700 dark:text-amber-400">
          Waiting for your approval.{" "}
          <Link href={`/app/${tenantId}/approvals`} className="underline">
            Review it
          </Link>
        </p>
      ) : null}
      {result ? <TeamReport result={result} tenantId={tenantId} /> : null}
      <Link href={`/app/${tenantId}/tasks/${taskId}`} className="mt-2 inline-block underline">
        Task details
      </Link>
    </section>
  );
}

function TeamReport({ result, tenantId }: { result: TaskResult; tenantId: string }) {
  const documents = result.documents ?? [];
  if (result.state !== "completed") {
    return (
      <p role="alert" className="mt-3 text-red-700 dark:text-red-400">
        This request {result.state === "cancelled" ? "was cancelled" : "could not be completed"}.{" "}
        {result.state === "failed"
          ? failureText(result.error_code)
          : "Nothing further will happen."}
      </p>
    );
  }
  return (
    <div
      className="mt-3 border-t border-neutral-300 pt-3 dark:border-neutral-700"
      data-testid="team-report"
    >
      {result.complete === null ? null : (
        <p
          className={
            result.complete
              ? "text-emerald-700 dark:text-emerald-400"
              : "text-amber-700 dark:text-amber-400"
          }
        >
          {result.complete
            ? "Complete: every part of the plan finished."
            : `Partly covered${result.coverage ? ` (${result.coverage})` : ""}.`}
        </p>
      )}
      {result.reasons.length > 0 ? (
        <ul className="ml-4 list-disc text-xs text-neutral-600 dark:text-neutral-400">
          {result.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      ) : null}
      {documents.length > 0 ? (
        <p className="text-xs break-words text-neutral-600 dark:text-neutral-400">
          Documents used:{" "}
          {documents.map((d, i) => (
            <span key={d.id}>
              {i > 0 ? ", " : ""}
              <Link href={`/app/${tenantId}/knowledge/${d.id}`} className="underline">
                {d.title}
              </Link>
            </span>
          ))}
        </p>
      ) : null}
      {result.children.length > 0 ? (
        <details className="mt-2">
          <summary className="cursor-pointer text-xs text-neutral-600 dark:text-neutral-400">
            What each specialist produced ({result.children.length})
          </summary>
          {result.children.map((c) => (
            <div key={c.task_id} className="mt-2">
              <p className="text-xs font-medium">{c.agent_name ?? "Specialist"}</p>
              <p className="whitespace-pre-wrap text-xs text-neutral-700 dark:text-neutral-300">
                {c.text ? <AnswerText text={c.text} /> : `(${c.status})`}
              </p>
            </div>
          ))}
        </details>
      ) : null}
    </div>
  );
}

"use client";

import { useState } from "react";

import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import { cancelTask, type Task } from "@/lib/api/tasks";

const BUTTON = "rounded-xl border px-3 py-2 text-xs disabled:opacity-50";

/** Ends a task for good, for owners and members. Asks once, because it cannot be undone. */
export function StopTask({
  tenantId,
  taskId,
  onStopped,
}: {
  tenantId: string;
  taskId: string;
  onStopped?: (task: Task) => void;
}) {
  const { me } = useOffice();
  const { explain } = useGuard();
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const role = me?.memberships.find((m) => m.tenant_id === tenantId)?.role;
  if (role !== "owner" && role !== "member") return null;

  async function stop() {
    setBusy(true);
    setProblem(null);
    try {
      const stopped = await cancelTask(tenantId, taskId);
      setAsking(false);
      onStopped?.(stopped);
    } catch (e) {
      setProblem(explain(e, "It could not be stopped. It may have ended already.") ?? null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      {asking ? (
        <>
          <p role="status">
            Stop this task for good? Work it gave to other agents stops too. What is already done
            stays done.
          </p>
          <button
            type="button"
            disabled={busy}
            onClick={() => void stop()}
            className={`${BUTTON} border-red-700 bg-red-700 text-white hover:bg-red-800`}
          >
            {busy ? "Stopping…" : "Yes, stop it"}
          </button>
          <button
            type="button"
            autoFocus
            disabled={busy}
            onClick={() => setAsking(false)}
            className={`${BUTTON} border-(--line) bg-(--surface) text-(--ink) hover:border-(--accent)`}
          >
            Keep it going
          </button>
        </>
      ) : (
        <button
          type="button"
          onClick={() => setAsking(true)}
          className={`${BUTTON} border-(--line) bg-(--surface) text-red-700 hover:border-red-700 dark:text-red-400`}
        >
          Stop
        </button>
      )}
      {problem ? (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {problem}
        </p>
      ) : null}
    </div>
  );
}

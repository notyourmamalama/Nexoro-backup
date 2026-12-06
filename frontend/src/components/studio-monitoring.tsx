"use client";

import { useState, type FormEvent } from "react";

import {
  getTaskMonitor,
  getTenantMonitor,
  monitorPath,
  type TaskMonitor,
  type TenantMonitor,
} from "../lib/api/studio";
import { useGuard } from "./use-guard";

const FIELD = "rounded-md border border-neutral-300 px-2 py-1 dark:border-neutral-700";
const BUTTON =
  "w-fit rounded-md border border-neutral-300 px-3 py-1 text-sm dark:border-neutral-700";
const pairs = (counts: Record<string, number>) =>
  Object.entries(counts)
    .map(([k, n]) => `${k}: ${n}`)
    .join(", ") || "none";

/** Staff look at a client's agents, queue, errors, recent tasks, usage and one task's trace. Metadata only: states,
 * codes, counts and times. The client's own words never reach staff, and each read is audited by the server. */
export function StudioMonitoring() {
  const { explain } = useGuard();
  const [overview, setOverview] = useState<TenantMonitor | null>(null);
  const [trace, setTrace] = useState<TaskMonitor | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function look(form: FormEvent<HTMLFormElement>) {
    form.preventDefault();
    const data = new FormData(form.currentTarget);
    const text = (name: string) => String(data.get(name) ?? "");
    const task = text("task");
    const path = monitorPath(text("client"), text("window"), task);
    if (path === "")
      return setProblem("Give a client id, a window from 1 to 100, and a valid task id if any.");
    try {
      setProblem(null);
      if (task.trim() === "") setOverview(await getTenantMonitor(path));
      else setTrace(await getTaskMonitor(path));
    } catch (error) {
      setProblem(explain(error, "Could not read the client's activity.") ?? null);
    }
  }

  return (
    <section className="flex flex-col gap-3">
      <form onSubmit={(e) => void look(e)} className="flex flex-col gap-3">
        <h2 className="text-lg font-medium">Client agents and tasks</h2>
        <label className="flex flex-col gap-1 text-sm">
          Client id
          <input name="client" required className={FIELD} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          Newest tasks to show (1 to 100)
          <input name="window" inputMode="numeric" defaultValue="50" className={FIELD} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          Task id (empty for the overview)
          <input name="task" className={FIELD} />
        </label>
        <button type="submit" className={BUTTON}>
          Look
        </button>
        {problem && (
          <p role="alert" className="text-red-700">
            {problem}
          </p>
        )}
      </form>
      {overview && (
        <div aria-label="Client overview" className="flex flex-col gap-1 text-sm">
          <p>Queue: {pairs(overview.queue)}</p>
          <p>Errors: {pairs(overview.errors)}</p>
          <p>
            Usage:{" "}
            {overview.usage.map((u) => `${u.category} ${u.quantity} ${u.unit}`).join(", ") ||
              "none"}
          </p>
          <p>
            Agents:{" "}
            {overview.agents
              .map((a) => `${a.id} (${a.lifecycle}${a.staff_stopped ? ", stopped by staff" : ""})`)
              .join(", ") || "none"}
          </p>
          <ul>
            {overview.recent.map((t) => (
              <li key={t.id}>
                {t.id} — {t.status}
                {t.error_code ? ` (${t.error_code})` : ""}, attempt {t.attempts} of {t.max_attempts}
              </li>
            ))}
          </ul>
        </div>
      )}
      {trace && (
        <div aria-label="Task trace" className="flex flex-col gap-1 text-sm">
          <p>
            Task {trace.task.id}: {trace.task.status}
            {trace.task.error_code ? ` (${trace.task.error_code})` : ""}
          </p>
          <ul>
            {trace.steps.map((s) => (
              <li key={s.id}>
                Step {s.step_order}: {s.status}
                {s.error_code ? ` (${s.error_code})` : ""}
              </li>
            ))}
          </ul>
          <p>Events: {trace.events.map((e) => e.type).join(", ") || "none"}</p>
        </div>
      )}
    </section>
  );
}

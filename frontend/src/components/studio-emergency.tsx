"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";

import { getExecutionState, sendStop, stopRequest, type StopScope } from "../lib/api/studio";
import { useGuard } from "./use-guard";

/** Emergency controls for staff: stop or resume ALL execution, one client, or one agent. A reason is required and the
 * server records it. Nothing is assumed: after every action the page asks the server whether execution is stopped. */
export function StudioEmergency() {
  const { explain } = useGuard();
  const [stopped, setStopped] = useState<boolean | null>(null);
  const [scope, setScope] = useState<StopScope>("all");
  const [done, setDone] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  const refresh = useCallback(
    () =>
      getExecutionState().then(
        (state) => setStopped(state.stopped),
        () => setStopped(null),
      ),
    [],
  );
  useEffect(() => void refresh(), [refresh]);

  async function submit(form: FormEvent<HTMLFormElement>) {
    form.preventDefault();
    const stop = (form.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "stop";
    const data = new FormData(form.currentTarget);
    const text = (name: string) => String(data.get(name) ?? "");
    const request = stopRequest(scope, text("tenant"), text("agent"), stop, text("reason"));
    setDone(null);
    if (typeof request === "string") return setProblem(request);
    try {
      setProblem(null);
      await sendStop(request);
      setDone(
        stop
          ? "Stopped. The reason is in the audit log."
          : "Resumed. The reason is in the audit log.",
      );
      await refresh();
    } catch (error) {
      setProblem(explain(error, "Could not change the stop.") ?? null);
    }
  }

  const field = "rounded-md border border-neutral-300 px-2 py-1 dark:border-neutral-700";
  return (
    <section aria-labelledby="emergency" className="flex flex-col gap-3">
      <h2 id="emergency" className="text-lg font-medium">
        Emergency controls
      </h2>
      <p role="status" className="text-sm">
        {stopped === null
          ? "Execution state unknown."
          : stopped
            ? "All execution is STOPPED."
            : "Execution is running."}
      </p>
      <form className="flex flex-col gap-3" onSubmit={(e) => void submit(e)}>
        <label className="flex flex-col gap-1 text-sm">
          What to stop or resume
          <select
            name="scope"
            value={scope}
            onChange={(e) => setScope(e.target.value as StopScope)}
            className={field}
          >
            <option value="all">All execution</option>
            <option value="tenant">One client</option>
            <option value="agent">One agent</option>
          </select>
        </label>
        {scope !== "all" && (
          <label className="flex flex-col gap-1 text-sm">
            Client id
            <input name="tenant" className={field} />
          </label>
        )}
        {scope === "agent" && (
          <label className="flex flex-col gap-1 text-sm">
            Agent id
            <input name="agent" className={field} />
          </label>
        )}
        <label className="flex flex-col gap-1 text-sm">
          Reason (required)
          <input name="reason" required maxLength={500} className={field} />
        </label>
        <div className="flex gap-2">
          <button
            type="submit"
            value="stop"
            className="w-fit rounded-md border border-red-700 px-3 py-1 text-sm text-red-700"
          >
            Stop
          </button>
          <button
            type="submit"
            value="resume"
            className="w-fit rounded-md border border-neutral-300 px-3 py-1 text-sm dark:border-neutral-700"
          >
            Resume
          </button>
        </div>
        {problem && (
          <p role="alert" className="text-red-700">
            {problem}
          </p>
        )}
        {done && <p role="status">{done}</p>}
      </form>
    </section>
  );
}

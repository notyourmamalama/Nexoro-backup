"use client";

import { useState } from "react";

import {
  getTaskMonitor,
  monitorPath,
  type MonitoredTask,
  type TaskMonitor,
} from "../lib/api/studio";
import { serverSaid } from "../lib/api/studio-view";
import {
  ClientName,
  DataTable,
  Dialog,
  Id,
  Note,
  Pill,
  Skeleton,
  when,
  type Tone,
} from "./studio-ui";
import { useGuard } from "./use-guard";

const TONES: Record<string, Tone> = {
  running: "live",
  awaiting_approval: "warn",
  paused: "warn",
  retrying: "warn",
  completed: "ok",
  failed: "bad",
};
const words = (code: string) => code.replaceAll("_", " ").replaceAll(".", ": ");

export function Status({ value }: { value: string }) {
  return <Pill tone={TONES[value] ?? "idle"}>{words(value)}</Pill>;
}

export type TaskRow = MonitoredTask & { tenant: string };

/** Tasks as metadata only: states, codes, counts and times. The client's own words never reach staff. A trace is a
 * separate read, which the server audits. */
export function TaskTable({
  tasks,
  empty,
  showWorkspace,
}: {
  tasks: TaskRow[];
  empty: string;
  showWorkspace?: boolean;
}) {
  const { explain } = useGuard();
  const [open, setOpen] = useState<TaskRow | null>(null);
  const [trace, setTrace] = useState<TaskMonitor | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  function look(task: TaskRow) {
    setOpen(task);
    setTrace(null);
    setProblem(null);
    getTaskMonitor(monitorPath(task.tenant, "", task.id)).then(setTrace, (error: unknown) =>
      setProblem(serverSaid(error) ?? explain(error, "Could not read the task.")),
    );
  }

  return (
    <>
      <DataTable
        caption="Tasks"
        rows={tasks}
        rowKey={(t) => t.id}
        empty={empty}
        columns={[
          { label: "Task", cell: (t) => <Id value={t.id} /> },
          ...(showWorkspace
            ? [{ label: "Workspace", cell: (t: TaskRow) => <ClientName id={t.tenant} /> }]
            : []),
          {
            label: "Agent",
            cell: (t) =>
              t.agent_id ? <Id value={t.agent_id} /> : <span className="st-muted">none yet</span>,
          },
          { label: "Status", cell: (t) => <Status value={t.status} /> },
          {
            label: "Error",
            cell: (t) =>
              t.error_code ? words(t.error_code) : <span className="st-muted">none</span>,
          },
          {
            label: "Attempt",
            cell: (t) => (
              <span className="st-num">
                {t.attempts} of {t.max_attempts}
              </span>
            ),
          },
          { label: "Created", cell: (t) => <span className="st-num">{when(t.created_at)}</span> },
          {
            label: "Actions",
            end: true,
            cell: (t) => (
              <button type="button" className="st-btn" data-small onClick={() => look(t)}>
                View steps
              </button>
            ),
          },
        ]}
      />
      {open ? (
        <Dialog title="Task steps" onClose={() => setOpen(null)}>
          <p className="mb-3">
            <Id value={open.id} />
          </p>
          {problem ? (
            <Note tone="bad">{problem}</Note>
          ) : !trace ? (
            <Skeleton />
          ) : (
            <div className="flex flex-col gap-4">
              <Status value={trace.task.status} />
              <div>
                <h3 className="font-medium">Steps</h3>
                {trace.steps.length === 0 ? (
                  <p className="st-muted">No steps recorded.</p>
                ) : (
                  <ol className="flex flex-col gap-1">
                    {trace.steps.map((s) => (
                      <li key={s.id} className="flex justify-between gap-4">
                        <span>
                          Step {s.step_order}
                          {s.error_code ? `: ${words(s.error_code)}` : ""}
                        </span>
                        <Status value={s.status} />
                      </li>
                    ))}
                  </ol>
                )}
              </div>
              <div>
                <h3 className="font-medium">Events</h3>
                <ol className="flex flex-col gap-1">
                  {trace.events.map((e) => (
                    <li key={e.seq} className="flex justify-between gap-4">
                      <span>{words(e.type)}</span>
                      <span className="st-muted st-small st-num">{when(e.created_at)}</span>
                    </li>
                  ))}
                </ol>
              </div>
            </div>
          )}
        </Dialog>
      ) : null}
    </>
  );
}

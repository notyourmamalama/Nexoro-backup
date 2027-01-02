/** The notifications behind the bell and the overview's task lists. No fetching here, so each state can be rendered in a test. */

import Link from "next/link";

import {
  APPROVAL_ROWS,
  TASK_ROWS,
  notices,
  requests,
  type Notice,
  type Request,
} from "../lib/api/dashboard";
import { allRead, isUnread, type Marks } from "../lib/api/notices";
import { plainTitle } from "../lib/api/task-view";
import type { Approval, Task } from "../lib/api/tasks";

export type Part<T> =
  { state: "loading" } | { state: "error"; message: string } | { state: "ok"; data: T };

const SHOWN = 5;
const muted = "text-sm text-neutral-500";
const row =
  "flex justify-between gap-3 rounded-md px-3 py-2 text-sm hover:bg-neutral-100 dark:hover:bg-neutral-900";

const stacked =
  "flex flex-col rounded-md px-3 py-2 text-sm hover:bg-neutral-100 dark:hover:bg-neutral-900";

function Section<T>({
  id,
  title,
  part,
  count,
  children,
}: {
  id: string;
  title: string;
  part: Part<T>;
  count?: string;
  children: (data: T) => React.ReactNode;
}) {
  return (
    <section aria-labelledby={id} className="min-w-0">
      <h2 id={id} className="mb-2 font-medium">
        {title}
        {count !== undefined ? <span data-testid={`${id}-count`}> ({count})</span> : null}
      </h2>
      {part.state === "loading" ? (
        <p className={muted}>Loading…</p>
      ) : part.state === "error" ? (
        <p role="alert" className="text-sm text-red-700 dark:text-red-400">
          {part.message}
        </p>
      ) : (
        children(part.data)
      )}
    </section>
  );
}

function Requests({ tenantId, list }: { tenantId: string; list: Request[] }) {
  return (
    <ul className="flex flex-col gap-1">
      {list.slice(0, SHOWN).map((r) => (
        <li key={r.task.id}>
          <Link href={`/app/${tenantId}/tasks/${r.task.id}`} className={row}>
            <span className="min-w-0 truncate">{plainTitle(r.task.title)}</span>
            <span className="shrink-0 text-neutral-500">{r.label}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

export function Notifications({
  tenantId,
  tasks,
  approvals,
  now,
  marks = null,
  decides = true,
  onRead = () => {},
  problem = null,
}: {
  tenantId: string;
  tasks: Part<Task[]>;
  approvals: Part<Approval[]>;
  now: number;
  /** null while unknown: then nothing is marked as new */
  marks?: Marks | null;
  /** whether this person may approve */
  decides?: boolean;
  onRead?: (seen: { until?: string; ids: string[] }) => void;
  /** why the last mark was not saved */
  problem?: string | null;
}) {
  const list = notices(
    tasks.state === "ok" ? tasks.data : [],
    approvals.state === "ok" ? approvals.data : [],
    now,
    marks?.off,
  );
  const unread = (n: Notice) => marks !== null && isUnread(n, marks);
  const waiting = list.filter((n) => n.kind === "approval");
  const finished = list.filter((n) => n.kind !== "approval");
  const loading = tasks.state === "loading" || approvals.state === "loading";
  const complete = tasks.state === "ok" && approvals.state === "ok";
  return (
    <section aria-labelledby="notifications">
      <div className="mb-2 flex items-center justify-between gap-3">
        <h2 id="notifications" className="font-medium">
          Notifications
        </h2>
        {list.some(unread) ? (
          <button
            type="button"
            onClick={() => onRead(allRead(list))}
            className="-my-2 min-h-10 cursor-pointer text-sm underline underline-offset-4"
          >
            Mark all as read
          </button>
        ) : null}
      </div>
      {problem ? (
        <p role="alert" className="text-sm text-red-700 dark:text-red-400">
          {problem}
        </p>
      ) : null}
      {[tasks, approvals].map((part, i) =>
        part.state === "error" ? (
          <p key={i} role="alert" className="text-sm text-red-700 dark:text-red-400">
            {part.message}
          </p>
        ) : null,
      )}
      {loading ? <p className={muted}>Loading…</p> : null}
      {approvals.state === "ok" && waiting.length > 0 ? (
        <p className={muted} data-testid="approvals-count">
          {waiting.length}
          {approvals.data.length >= APPROVAL_ROWS ? " or more" : ""} waiting for{" "}
          {decides ? "your" : "an owner's"} approval
        </p>
      ) : null}
      {list.length > 0 ? (
        <ul className="flex flex-col gap-1">
          {[...waiting.slice(0, SHOWN), ...finished.slice(0, SHOWN)].map((n) => (
            <li key={n.key} data-kind={n.kind}>
              <Link
                href={`/app/${tenantId}${n.path}`}
                onClick={() => unread(n) && onRead({ ids: [n.id] })}
                className={stacked}
              >
                <span className="flex items-center gap-2">
                  {unread(n) ? (
                    <span className="size-2 shrink-0 rounded-full bg-(--accent)">
                      <span className="sr-only">New: </span>
                    </span>
                  ) : null}
                  <span className={`truncate ${unread(n) ? "font-semibold" : ""}`}>
                    {plainTitle(n.title)}
                  </span>
                </span>
                <span className="text-neutral-500">
                  {n.kind === "approval" && !decides ? "Waits for an owner's approval" : n.text}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      ) : complete ? (
        <p className={muted}>
          No notifications. Results, failures and approval requests appear here.
        </p>
      ) : null}
      {waiting.length > 0 ? (
        <Link href={`/app/${tenantId}/approvals`} className="text-sm underline">
          Open approvals
        </Link>
      ) : null}
      {finished.length > SHOWN ? (
        <p className={muted}>
          Older ones are on the{" "}
          <Link href={`/app/${tenantId}/tasks`} className="underline">
            Tasks page
          </Link>
          .
        </p>
      ) : null}
    </section>
  );
}

export function TaskLists({ tenantId, tasks }: { tenantId: string; tasks: Part<Task[]> }) {
  const all = tasks.state === "ok" ? requests(tasks.data) : [];
  const active = all.filter((r) => r.active);
  const more = (full: boolean, n: number) => `${n}${full ? " or more" : ""}`;
  const capped = tasks.state === "ok" && tasks.data.length >= TASK_ROWS;

  return (
    <>
      <Section
        id="active"
        title="Active tasks"
        part={tasks}
        count={tasks.state === "ok" ? more(capped, active.length) : undefined}
      >
        {() =>
          active.length === 0 ? (
            <p className={muted}>No task is running right now.</p>
          ) : (
            <Requests tenantId={tenantId} list={active} />
          )
        }
      </Section>

      <Section id="recent" title="Recent tasks" part={tasks}>
        {() =>
          all.length === 0 ? (
            <p className={muted}>No tasks yet. Ask the Lead Agent for something.</p>
          ) : (
            <>
              <Requests tenantId={tenantId} list={all} />
              <Link href={`/app/${tenantId}/tasks`} className="text-sm underline">
                Open task history
              </Link>
              {capped ? (
                <p className={muted}>Counted from the newest {TASK_ROWS} task records.</p>
              ) : null}
            </>
          )
        }
      </Section>
    </>
  );
}

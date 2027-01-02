"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import {
  everyWorkspace,
  listWorkspaces,
  matchingClients,
  type WorkspaceList,
} from "../lib/api/studio";
import { notOffered, serverSaid } from "../lib/api/studio-view";
import { StopForm } from "./studio-emergency";
import { useStudio } from "./studio-store";
import {
  ClientName,
  count,
  DataTable,
  Dialog,
  Field,
  Icon,
  Note,
  Panel,
  Pill,
  Skeleton,
  Unavailable,
  when,
} from "./studio-ui";
import { useGuard } from "./use-guard";

const PAGE = 20;

export type Change = { id: string; way: "stop" | "resume" };

export function ChangeDialog({ change, onClose }: { change: Change; onClose: () => void }) {
  return (
    <Dialog
      title={change.way === "stop" ? "Suspend workspace" : "Reactivate workspace"}
      onClose={onClose}
    >
      <p className="mb-3">
        <ClientName id={change.id} />
      </p>
      <StopForm scope="tenant" tenant={change.id} only={change.way} />
    </Dialog>
  );
}

type Read = { list: WorkspaceList | null; missing: boolean; problem: string | null };

/** One page of the server's own list, or with `every` all of it. Read when shown, after a staff action in this tab, and on `again`. */
export function useWorkspaceList(
  status: string,
  limit: number,
  offset: number,
  only?: string,
  every = false,
) {
  const { actions, learn } = useStudio();
  const { explain } = useGuard();
  const [read, setRead] = useState<Read>({ list: null, missing: false, problem: null });
  const [turn, setTurn] = useState(0);
  const asked = `${status} ${limit} ${offset} ${only} ${every} ${turn} ${actions.length}`;
  const [answered, setAnswered] = useState("");
  useEffect(() => {
    let live = true; // an answer for a page already left must not replace the newer one
    const show = (next: Read) => {
      if (!live) return;
      setRead(next);
      setAnswered(asked);
    };
    (every ? everyWorkspace(status) : listWorkspaces(status, limit, offset, only)).then(
      (list) => {
        learn(list.tenants);
        show({ list, missing: false, problem: null });
      },
      (error: unknown) => {
        const missing = notOffered(error);
        const problem = missing
          ? null
          : (serverSaid(error) ?? explain(error, "Could not read the list of workspaces."));
        show({ list: null, missing, problem });
      },
    );
    return () => {
      live = false;
    };
  }, [asked, status, limit, offset, only, every, learn, explain]);
  return { ...read, busy: answered !== asked, again: () => setTurn((n) => n + 1) };
}

/** Every client workspace on the platform, from the server. */
export function AllWorkspaces({ onChange }: { onChange: (change: Change) => void }) {
  const [status, setStatus] = useState("all");
  const [page, setPage] = useState(0);
  const [query, setQuery] = useState("");
  const searching = query.trim() !== "";
  const { list, missing, problem, busy, again } = useWorkspaceList(
    status,
    PAGE,
    searching ? 0 : page * PAGE,
    undefined,
    searching,
  );

  if (missing)
    return (
      <Panel title="All workspaces" flush>
        <Unavailable title="This server does not offer the full list yet.">
          Open a workspace by its id, or use the ones opened in this browser below.
        </Unavailable>
      </Panel>
    );

  const all = list ? list.active + list.suspended : 0;
  const found = searching && list ? matchingClients(list.tenants, query) : null;
  const shown = found ? found.slice(page * PAGE, (page + 1) * PAGE) : list?.tenants.slice(0, PAGE);
  const reading = !problem && (searching ? busy : !list && busy); // no "nothing found" from a part of the list
  const matching = !list
    ? 0
    : found
      ? found.length
      : status === "active"
        ? list.active
        : status === "suspended"
          ? list.suspended
          : all;
  const pages = Math.max(1, Math.ceil(matching / PAGE));
  return (
    <Panel
      title="All workspaces"
      flush
      note={
        list
          ? `${count(all)} on the platform: ${count(list.active)} active, ${count(list.suspended)} suspended. Each read is recorded in the audit log.`
          : "Each read is recorded in the audit log."
      }
      actions={
        <div className="flex flex-wrap items-end gap-2">
          <Field label="Search all clients">
            <input
              type="search"
              value={query}
              placeholder="Part of a name or id"
              className="st-input"
              onChange={(e) => {
                setQuery(e.target.value);
                setPage(0);
              }}
            />
          </Field>
          <Field label="Status">
            <select
              value={status}
              className="st-input"
              onChange={(e) => {
                setStatus(e.target.value);
                setPage(0);
              }}
            >
              <option value="all">All</option>
              <option value="active">Active</option>
              <option value="suspended">Suspended</option>
            </select>
          </Field>
          <button type="button" className="st-btn" disabled={busy} onClick={again}>
            <Icon name="refresh" size={14} />
            {busy ? "Reading…" : "Refresh"}
          </button>
        </div>
      }
    >
      {problem ? (
        <div className="st-body">
          <Note tone="bad">{problem}</Note>
        </div>
      ) : null}
      {reading ? <Skeleton /> : null}
      {shown && !reading ? (
        <DataTable
          caption="All client workspaces"
          rows={shown}
          rowKey={(t) => t.id}
          empty={
            searching
              ? "No client matches this search."
              : page > 0
                ? "Nothing on this page any more. Go back a page."
                : status === "all"
                  ? "There are no client workspaces yet."
                  : "No workspace has this status."
          }
          columns={[
            { label: "Workspace", cell: (t) => <ClientName id={t.id} /> },
            {
              label: "Status",
              cell: (t) => (
                <Pill tone={t.status === "active" ? "ok" : "bad"}>
                  {t.status === "active" ? "Active" : "Suspended"}
                </Pill>
              ),
            },
            {
              label: "Created",
              cell: (t) => <span className="st-num">{when(t.created_at)}</span>,
            },
            {
              label: "Actions",
              end: true,
              cell: (t) => (
                <div className="st-actions">
                  <Link href={`/studio/workspaces/${t.id}`} className="st-btn" data-small>
                    Open
                  </Link>
                  {t.status === "active" ? (
                    <button
                      type="button"
                      className="st-btn"
                      data-small
                      data-kind="danger"
                      onClick={() => onChange({ id: t.id, way: "stop" })}
                    >
                      Suspend
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="st-btn"
                      data-small
                      onClick={() => onChange({ id: t.id, way: "resume" })}
                    >
                      Reactivate
                    </button>
                  )}
                </div>
              ),
            },
          ]}
        />
      ) : null}
      {list && !reading && (pages > 1 || page > 0) ? (
        <nav
          aria-label="Pages of all workspaces"
          className="flex items-center justify-between gap-4 border-t border-(--line) px-4 py-3"
        >
          <span className="st-muted st-small">
            Page {page + 1} of {pages}
          </span>
          <span className="st-actions">
            <button
              type="button"
              className="st-btn"
              data-small
              disabled={busy || page === 0}
              onClick={() => setPage(page - 1)}
            >
              Previous
            </button>
            <button
              type="button"
              className="st-btn"
              data-small
              disabled={busy || page >= pages - 1}
              onClick={() => setPage(page + 1)}
            >
              Next
            </button>
          </span>
        </nav>
      ) : null}
    </Panel>
  );
}

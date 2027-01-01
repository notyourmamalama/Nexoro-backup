"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { createClient, newClient } from "../lib/api/studio";
import { workspaceRows, type Saved, type Sort } from "../lib/api/studio-view";
import { AllWorkspaces, ChangeDialog, type Change } from "./studio-directory";
import { Coverage, OpenById } from "./studio-picker";
import { useStudio } from "./studio-store";
import {
  ActionForm,
  ClientName,
  count,
  DataTable,
  Dialog,
  Field,
  Icon,
  must,
  PageHeader,
  Panel,
  Pill,
  when,
} from "./studio-ui";

const PAGE = 10;
const DAY = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });
const none = (why: string) => (
  <span className="st-muted" title={why}>
    not shared
  </span>
);

/** The last status set from this browser, said as such: the server cannot be asked for the present one. */
export function SavedStatus({ saved }: { saved: Saved | undefined }) {
  if (!saved?.status) return <Pill tone="none">Not known</Pill>;
  return (
    <span className="inline-flex flex-wrap items-baseline gap-x-2">
      <Pill tone={saved.status === "active" ? "ok" : "bad"}>
        {saved.status === "active" ? "Active" : "Suspended"}
      </Pill>
      {saved.statusAt ? (
        <span className="st-muted st-small">set here {when(saved.statusAt)}</span>
      ) : null}
    </span>
  );
}

/** Creates a client from its owner's email (an invitation is sent) or an existing account's id. */
export function CreateClientForm() {
  const { save } = useStudio();
  return (
    <ActionForm
      buttons={[{ label: "Create workspace", kind: "primary" }]}
      prepare={({ text }) => {
        const client = must(newClient(text("name"), text("owner"), text("status"), text("limit")));
        return {
          confirm:
            "email" in client
              ? {
                  title: "Send the invitation?",
                  impact: [
                    `An invitation email goes to ${client.email}.`,
                    "The workspace is created with a Lead Agent and served by the worker.",
                  ],
                  action: "Invite and create",
                }
              : undefined,
          run: async () => {
            const { tenant_id, name_saved } = await createClient(client);
            const now = Date.now();
            save(tenant_id, { createdAt: now, status: client.status, statusAt: now });
            return name_saved
              ? `Created ${client.name}.`
              : `Created the workspace ${tenant_id}, but its name was not saved. Give it on the client's page.`;
          },
        };
      }}
    >
      <Field label="Client name" hint="The client sees it and can change it." wide>
        <input name="name" required maxLength={160} autoComplete="off" className="st-input" />
      </Field>
      <Field
        label="Owner"
        hint="An email address sends an invitation. An existing account needs its user id."
        wide
      >
        <input name="owner" required spellCheck={false} className="st-input" />
      </Field>
      <Field label="Status">
        <select name="status" defaultValue="active" className="st-input">
          <option value="active">active</option>
          <option value="suspended">suspended</option>
        </select>
      </Field>
      <Field label="Token limit" hint="Empty means no limit.">
        <input name="limit" inputMode="numeric" className="st-input" />
      </Field>
    </ActionForm>
  );
}

export function CreateWorkspaceButton() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" className="st-btn" data-kind="primary" onClick={() => setOpen(true)}>
        <Icon name="plus" size={15} />
        Create workspace
      </button>
      {open ? (
        <Dialog title="Create a client workspace" onClose={() => setOpen(false)}>
          <CreateClientForm />
        </Dialog>
      ) : null}
    </>
  );
}

export function StudioWorkspaces() {
  const { saved, monitors, names, forget } = useStudio();
  const router = useRouter();
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("all");
  const [sort, setSort] = useState<Sort>("added");
  const [page, setPage] = useState(0);
  const [changing, setChanging] = useState<Change | null>(null);

  const rows = workspaceRows(saved, monitors, names, query, status, sort);
  const pages = Math.max(1, Math.ceil(rows.length / PAGE));
  const at = Math.min(page, pages - 1);

  return (
    <>
      <PageHeader title="Client workspaces" actions={<CreateWorkspaceButton />}>
        The server does not share a client&apos;s owner with staff.
      </PageHeader>
      <OpenById onOpen={(id) => router.push(`/studio/workspaces/${id}`)} />
      <AllWorkspaces onChange={setChanging} />
      <Coverage />
      <section className="st-panel">
        <header>
          <h2 className="w-full">Opened in this browser</h2>
          <div className="flex flex-1 flex-wrap items-end gap-3">
            <Field label="Search">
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
                <option value="unknown">Not known</option>
              </select>
            </Field>
            <Field label="Sort by">
              <select
                value={sort}
                className="st-input"
                onChange={(e) => setSort(e.target.value as Sort)}
              >
                <option value="added">Added to this list</option>
                <option value="created">Created</option>
                <option value="agents">Most agents</option>
                <option value="tokens">Most tokens</option>
              </select>
            </Field>
          </div>
        </header>
        <DataTable
          caption="Workspaces opened in this browser"
          rows={rows.slice(at * PAGE, (at + 1) * PAGE)}
          rowKey={(r) => r.saved.id}
          empty={
            saved.length === 0
              ? "No workspace yet. Open one by its id above, or create one."
              : "No workspace matches."
          }
          columns={[
            { label: "Workspace", cell: (r) => <ClientName id={r.saved.id} /> },
            {
              label: "Client owner",
              cell: () => none("The server does not share the owner with staff"),
            },
            { label: "Status", cell: (r) => <SavedStatus saved={r.saved} /> },
            {
              label: "Agents",
              cell: (r) =>
                r.agents === null ? (
                  <span className="st-muted">not&nbsp;read</span>
                ) : (
                  <span className="st-num">{count(r.agents)}</span>
                ),
            },
            {
              label: "Usage",
              cell: (r) =>
                r.tokens === null ? (
                  <span className="st-muted">not&nbsp;read</span>
                ) : (
                  <span className="st-num">{count(r.tokens)} tokens</span>
                ),
            },
            {
              label: "Created",
              cell: (r) =>
                r.saved.createdAt ? (
                  <span className="st-num">{DAY.format(new Date(r.saved.createdAt))}</span>
                ) : (
                  none("Known only for workspaces created in this browser")
                ),
            },
            {
              label: "Actions",
              end: true,
              cell: (r) => (
                <div className="st-actions">
                  <Link href={`/studio/workspaces/${r.saved.id}`} className="st-btn" data-small>
                    Open
                  </Link>
                  {r.saved.status !== "active" ? (
                    <button
                      type="button"
                      className="st-btn"
                      data-small
                      onClick={() => setChanging({ id: r.saved.id, way: "resume" })}
                    >
                      Reactivate
                    </button>
                  ) : null}
                  {r.saved.status !== "suspended" ? (
                    <button
                      type="button"
                      className="st-btn"
                      data-small
                      data-kind="danger"
                      onClick={() => setChanging({ id: r.saved.id, way: "stop" })}
                    >
                      Suspend
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className="st-icon-btn"
                    aria-label="Remove from this list"
                    title="Remove from this list (the workspace is not changed)"
                    onClick={() => forget(r.saved.id)}
                  >
                    <Icon name="close" size={14} />
                  </button>
                </div>
              ),
            },
          ]}
        />
        {pages > 1 ? (
          <nav
            aria-label="Pages"
            className="flex items-center justify-between gap-4 border-t border-(--line) px-4 py-3"
          >
            <span className="st-muted st-small">
              Page {at + 1} of {pages}, {count(rows.length)} workspaces
            </span>
            <span className="st-actions">
              <button
                type="button"
                className="st-btn"
                data-small
                disabled={at === 0}
                onClick={() => setPage(at - 1)}
              >
                Previous
              </button>
              <button
                type="button"
                className="st-btn"
                data-small
                disabled={at === pages - 1}
                onClick={() => setPage(at + 1)}
              >
                Next
              </button>
            </span>
          </nav>
        ) : null}
      </section>
      {changing ? <ChangeDialog change={changing} onClose={() => setChanging(null)} /> : null}
    </>
  );
}

export function StudioInvitations() {
  return (
    <>
      <PageHeader title="Invitations">
        Invite a client&apos;s owner by email. The workspace is created at the same time.
      </PageHeader>
      <Panel title="Invite an owner">
        <CreateClientForm />
      </Panel>
      <Panel title="Sent invitations">
        <p className="st-muted">
          Not available. The server has no list of invitations, so Studio cannot show which were
          accepted, resend one or withdraw it.
        </p>
      </Panel>
    </>
  );
}

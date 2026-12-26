"use client";

import { useParams, useSearchParams } from "next/navigation";
import Link from "next/link";
import { useEffect, useState } from "react";

import { isId } from "../lib/api/studio";
import { totals } from "../lib/api/studio-view";
import { AgentTable } from "./studio-agents";
import { StopForm } from "./studio-emergency";
import { StudioEntitlements } from "./studio-entitlements";
import { StudioIntegrations } from "./studio-integrations";
import { TaskTable } from "./studio-monitoring";
import { StudioPermissions } from "./studio-permissions";
import { Workspace, WithWorkspace } from "./studio-picker";
import { StudioSkills } from "./studio-skills";
import { StudioSpecialist } from "./studio-specialist";
import { useStudio, type Snapshot } from "./studio-store";
import { Dialog, count, Id, Note, PageHeader, Panel, Unavailable, when } from "./studio-ui";
import { TokenBars } from "./studio-usage";
import { SavedStatus } from "./studio-workspaces";

const TABS = [
  ["overview", "Overview"],
  ["agents", "AI workforce"],
  ["access", "Integrations and access"],
  ["limits", "Limits and plan"],
  ["activity", "Activity"],
] as const;

/** A workspace at its own address. */
export function StudioWorkspacePage() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const tenant = tenantId.toLowerCase();
  const { setCurrent } = useStudio();
  const valid = isId(tenant);
  useEffect(() => {
    if (valid) setCurrent(tenant);
  }, [tenant, valid, setCurrent]);
  return (
    <>
      <PageHeader title="Client workspace">
        <Link href="/studio/workspaces" className="st-text-link">
          All client workspaces
        </Link>
      </PageHeader>
      {valid ? (
        <Workspace key={tenant} tenant={tenant}>
          {(snapshot) => <WorkspaceDetail tenant={tenant} snapshot={snapshot} />}
        </Workspace>
      ) : (
        <Note tone="bad">This address does not hold a workspace id.</Note>
      )}
    </>
  );
}

/** The same detail, for whichever workspace is chosen. */
export function StudioClient() {
  return (
    <>
      <PageHeader title="Client details">
        Everything staff can see and change for one workspace.
      </PageHeader>
      <WithWorkspace>
        {(tenant, snapshot) => <WorkspaceDetail tenant={tenant} snapshot={snapshot} />}
      </WithWorkspace>
    </>
  );
}

function WorkspaceDetail({ tenant, snapshot }: { tenant: string; snapshot: Snapshot }) {
  const { saved, read } = useStudio();
  const tab = useSearchParams().get("tab") ?? "overview";
  const [adding, setAdding] = useState(false);
  const [changing, setChanging] = useState(false);
  const { data } = snapshot;
  const sums = totals([data]);
  const entry = saved.find((s) => s.id === tenant);
  const tasks = data.recent.map((t) => ({ ...t, tenant }));
  const refresh = () => void read(tenant).catch(() => {}); // the action itself worked; the page keeps its last read

  return (
    <>
      <nav aria-label="Workspace sections" className="st-tabs">
        {TABS.map(([id, label]) => (
          <Link
            key={id}
            href={`?tab=${id}`}
            scroll={false}
            aria-current={tab === id ? "page" : undefined}
          >
            {label}
          </Link>
        ))}
      </nav>
      {tab === "agents" ? (
        <Panel
          title="Assigned AI workforce"
          flush
          actions={
            <button type="button" className="st-btn" data-small onClick={() => setAdding(true)}>
              Add specialist
            </button>
          }
        >
          <AgentTable monitors={{ [tenant]: data }} />
          {adding ? (
            <Dialog title="Add a specialist" onClose={() => setAdding(false)}>
              <StudioSpecialist tenant={tenant} onDone={refresh} />
            </Dialog>
          ) : null}
        </Panel>
      ) : tab === "access" ? (
        <>
          <Note>
            The client&apos;s present connections, mailboxes and grants are not shown to staff. You
            need their ids to change them.
          </Note>
          <StudioIntegrations tenant={tenant} agents={data.agents} />
          <StudioPermissions tenant={tenant} agents={data.agents} />
          <StudioSkills tenant={tenant} agents={data.agents} />
        </>
      ) : tab === "limits" ? (
        <StudioEntitlements tenant={tenant} />
      ) : tab === "activity" ? (
        <Panel title="Recent activity" note="The newest 100 tasks." flush>
          <TaskTable tasks={tasks} empty="This workspace has no tasks yet." />
        </Panel>
      ) : (
        <>
          <dl className="st-metrics">
            {[
              ["Agents", sums.agents],
              ["Running tasks", sums.running],
              ["Waiting for approval", sums.approvals],
              ["Failed tasks", sums.failed],
              ["Tokens used", sums.input + sums.output],
            ].map(([label, n]) => (
              <div key={label}>
                <dt className="st-muted st-small">{label}</dt>
                <dd>{count(Number(n))}</dd>
              </div>
            ))}
          </dl>
          <div className="grid items-start gap-5 xl:grid-cols-2">
            <Panel
              title="Client information"
              actions={
                <button
                  type="button"
                  className="st-btn"
                  data-small
                  onClick={() => setChanging(true)}
                >
                  Suspend or reactivate
                </button>
              }
            >
              <dl className="grid grid-cols-[130px_1fr] gap-x-4 gap-y-2">
                <dt className="st-muted">Workspace</dt>
                <dd>
                  <Id value={tenant} />
                </dd>
                <dt className="st-muted">Status</dt>
                <dd>
                  <SavedStatus saved={entry} />
                </dd>
                <dt className="st-muted">Created</dt>
                <dd>{entry?.createdAt ? when(entry.createdAt) : "Not shared with staff"}</dd>
                <dt className="st-muted">Name and owner</dt>
                <dd>Not shared with staff</dd>
              </dl>
            </Panel>
            <Panel title="Problems" note="Tasks counted by error code." flush>
              {Object.keys(data.errors).length === 0 ? (
                <p className="st-body st-muted">No task has recorded an error.</p>
              ) : (
                <ul className="st-list">
                  {Object.entries(data.errors).map(([code, n]) => (
                    <li key={code}>
                      <span>{code.replaceAll("_", " ")}</span>
                      <span className="st-num">{count(n)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </Panel>
          </div>
          <Panel title="Tokens by agent" note="Actual consumption, not limits." flush>
            <TokenBars
              bars={data.agents.map((a) => {
                const own = totals([
                  { ...data, usage: data.usage.filter((u) => u.agent_id === a.id) },
                ]);
                return {
                  id: a.id,
                  label: `${a.coordinator ? "Lead" : "Specialist"} ${a.id.slice(0, 8)}`,
                  input: own.input,
                  output: own.output,
                };
              })}
            />
          </Panel>
          <Panel title="Enabled integrations" flush>
            <Unavailable title="Staff cannot list a client's integrations">
              The server lets staff connect an account and grant access, but does not return what is
              connected.{" "}
              <Link href="?tab=access" scroll={false} className="st-text-link">
                Connect or grant access
              </Link>
            </Unavailable>
          </Panel>
          <Panel title="Recent activity" flush>
            <TaskTable tasks={tasks.slice(0, 5)} empty="This workspace has no tasks yet." />
          </Panel>
        </>
      )}
      {changing ? (
        <Dialog title="Suspend or reactivate" onClose={() => setChanging(false)}>
          <StopForm scope="tenant" tenant={tenant} />
        </Dialog>
      ) : null}
    </>
  );
}

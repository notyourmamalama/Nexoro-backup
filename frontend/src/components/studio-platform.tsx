"use client";

import Link from "next/link";
import { useState, type ReactNode } from "react";

import { listPlans, newPlan, savePlan } from "../lib/api/studio";
import { totals } from "../lib/api/studio-view";
import { limitsText, MailboxChoice, useLoaded } from "./studio-entitlements";
import { ConnectorCatalog, StudioIntegrations } from "./studio-integrations";
import { StudioPermissions } from "./studio-permissions";
import { Coverage, WithWorkspace } from "./studio-picker";
import { StudioSkills } from "./studio-skills";
import { useStudio } from "./studio-store";
import {
  ActionForm,
  count,
  DataTable,
  Field,
  Icon,
  ClientName,
  Id,
  must,
  Note,
  PageHeader,
  Panel,
  Pill,
  Skeleton,
  Unavailable,
  when,
} from "./studio-ui";

/** The server's own checks by name; anything it does not check is said to be unchecked, never assumed to work. */
export function HealthList({ only = "" }: { only?: string }) {
  const { platform } = useStudio();
  const check = (name: string): ReactNode => {
    const ok = platform.checks?.[name];
    return ok === undefined ? (
      <Pill tone="none">{platform.checkedAt === null ? "Checking…" : "Not reported"}</Pill>
    ) : (
      <Pill tone={ok ? "ok" : "bad"}>{ok ? "Passing" : "Failing"}</Pill>
    );
  };
  const rows: [string, string, ReactNode][] = [
    [
      "API",
      platform.version ? `Version ${platform.version}` : "Answers requests",
      platform.checkedAt === null ? (
        <Pill tone="none">Checking…</Pill>
      ) : (
        <Pill tone={platform.api ? "ok" : "bad"}>{platform.api ? "Online" : "No answer"}</Pill>
      ),
    ],
    ["Database", "The API can query it", check("database")],
    ["Sign-in", "The signing keys can be fetched", check("auth")],
    ["Model configuration", "The routes are valid", check("model_config")],
    ["Model keys", "Each provider in use has a key set", check("model_keys")],
    [
      "Background execution",
      "Whether staff have stopped it",
      platform.stopped === null ? (
        <Pill tone="none">{platform.checkedAt === null ? "Checking…" : "Not known"}</Pill>
      ) : (
        <Pill tone={platform.stopped ? "bad" : "ok"}>
          {platform.stopped ? "Stopped" : "Allowed"}
        </Pill>
      ),
    ],
    [
      "Worker",
      "The API does not report the worker process",
      <Pill key="w" tone="none">
        Not available
      </Pill>,
    ],
    [
      "Model provider connection",
      "The API does not test calls to providers",
      <Pill key="p" tone="none">
        Not available
      </Pill>,
    ],
  ];
  return (
    <ul className="st-list">
      {rows
        .filter(([name]) => name.startsWith(only))
        .map(([name, note, state]) => (
          <li key={name}>
            <span className="min-w-0">
              <span className="block font-medium">{name}</span>
              <span className="st-muted st-small block">{note}</span>
            </span>
            {state}
          </li>
        ))}
    </ul>
  );
}

export function StudioHealth() {
  const { platform, refreshPlatform } = useStudio();
  const [busy, setBusy] = useState(false);
  return (
    <>
      <PageHeader
        title="Health and reliability"
        actions={
          <button
            type="button"
            className="st-btn"
            disabled={busy}
            onClick={() => {
              setBusy(true);
              void refreshPlatform().finally(() => setBusy(false));
            }}
          >
            <Icon name="refresh" size={15} />
            {busy ? "Checking…" : "Check now"}
          </button>
        }
      >
        {platform.checkedAt
          ? `Checked ${when(platform.checkedAt)}. Checked again every minute while this tab is open.`
          : "Checking…"}
      </PageHeader>
      <Panel title="Platform checks" flush>
        <HealthList />
      </Panel>
      <Panel title="History and incidents" flush>
        <Unavailable title="Only the present state is known">
          The backend keeps no uptime history and raises no incidents.
        </Unavailable>
      </Panel>
    </>
  );
}

export function StudioProviders() {
  return (
    <>
      <PageHeader title="Model providers">
        Providers and their keys are set in the backend&apos;s environment. Studio never receives a
        key.
      </PageHeader>
      <Panel title="Model checks" flush>
        <HealthList only="Model" />
      </Panel>
      <Panel title="Provider list" flush>
        <Unavailable title="The server does not list its providers">
          The checks above say whether the configuration is valid and every provider in use has a
          key. Which providers and models those are, and changing them, needs a backend endpoint
          that does not exist yet.
        </Unavailable>
      </Panel>
    </>
  );
}

/** Sections the backend has nothing for. Each says what is missing and what to use meanwhile. */
const MISSING: Record<string, { title: string; what: string; text: ReactNode }> = {
  templates: {
    title: "Agent templates",
    what: "There is no template library",
    text: (
      <>
        Every new workspace gets a default Lead Agent. Add a specialist from the workspace&apos;s{" "}
        <Link href="/studio/client?tab=agents" className="st-text-link">
          AI workforce
        </Link>{" "}
        tab.
      </>
    ),
  },
  routing: {
    title: "Model routing",
    what: "Routes cannot be read or changed here",
    text: (
      <>
        The backend reads its routes from its environment when it starts. What staff can choose is
        an agent&apos;s tier (nano, worker or boss), when{" "}
        <Link href="/studio/agents" className="st-text-link">
          publishing a version
        </Link>
        . The tier picks the route.
      </>
    ),
  },
  files: {
    title: "Files and storage",
    what: "Staff have no access to files",
    text: "Clients upload and download files in their own workspace. The server gives staff no list of files and no storage totals.",
  },
};

export function StudioMissing({ slug }: { slug: string }) {
  const { title, what, text } = MISSING[slug];
  return (
    <>
      <PageHeader title={title} />
      <Panel title="Status" flush>
        <Unavailable title={what}>{text}</Unavailable>
      </Panel>
    </>
  );
}

export function StudioSkillsPage() {
  return (
    <>
      <PageHeader title="Skills and capabilities">
        A skill gives an agent its tools. Skills belong to a client, and the server does not list
        them for staff.
      </PageHeader>
      <WithWorkspace>
        {(tenant, { data }) => <StudioSkills tenant={tenant} agents={data.agents} />}
      </WithWorkspace>
    </>
  );
}

export function StudioIntegrationsPage() {
  return (
    <>
      <PageHeader title="Integrations">
        Connect a client&apos;s accounts. Keys are sealed by the server and never shown.
      </PageHeader>
      <ConnectorCatalog />
      <WithWorkspace>
        {(tenant, { data }) => <StudioIntegrations tenant={tenant} agents={data.agents} />}
      </WithWorkspace>
    </>
  );
}

export function StudioPermissionsPage() {
  const { userId } = useStudio();
  return (
    <>
      <PageHeader title="Permissions">
        Who may use Master Studio, and what each client&apos;s agents may use.
      </PageHeader>
      <Panel title="Your access">
        <dl className="grid grid-cols-[130px_1fr] gap-x-4 gap-y-2">
          <dt className="st-muted">Account</dt>
          <dd>
            <Id value={userId} />
          </dd>
          <dt className="st-muted">Role</dt>
          <dd>Platform administrator</dd>
          <dt className="st-muted">Can do</dt>
          <dd>Everything in Master Studio. The server checks this again on each request.</dd>
        </dl>
      </Panel>
      <Panel title="Roles and administrators" flush>
        <Unavailable title="There is one staff role">
          The backend has no narrower staff roles, and no way to list, add or remove administrators
          from Studio.
        </Unavailable>
      </Panel>
      <WithWorkspace>
        {(tenant, { data }) => <StudioPermissions tenant={tenant} agents={data.agents} />}
      </WithWorkspace>
    </>
  );
}

export function StudioAudit() {
  const { actions } = useStudio();
  return (
    <>
      <PageHeader title="Audit logs">
        The database records every staff change and every read of a workspace: who, what, when and
        which workspace.
      </PageHeader>
      <Panel title="Platform audit history" flush>
        <Unavailable title="The log is written but cannot be read here yet">
          No endpoint returns it, so the history of staff actions and security events is only in the
          database.
        </Unavailable>
      </Panel>
      <Panel
        title="Your changes in this tab"
        note="Changes the server confirmed since you opened Studio. This is not the audit log."
        flush
      >
        <DataTable
          caption="Your changes in this tab"
          rows={actions.map((a, i) => ({ ...a, key: String(actions.length - i) }))}
          rowKey={(a) => a.key}
          empty="No changes yet."
          columns={[
            { label: "When", cell: (a) => <span className="st-num">{when(a.at)}</span> },
            { label: "What", cell: (a) => <span className="break-words">{a.text}</span> },
            {
              label: "Workspace",
              cell: (a) =>
                a.tenant ? <ClientName id={a.tenant} /> : <span className="st-muted">none</span>,
            },
          ]}
        />
      </Panel>
    </>
  );
}

export function StudioApprovals() {
  const { monitors } = useStudio();
  const rows = Object.entries(monitors)
    .map(([id, m]) => ({ id, waiting: totals([m]).approvals }))
    .filter((r) => r.waiting > 0);
  return (
    <>
      <PageHeader title="Approvals">
        A client&apos;s own people approve what its agents do. Staff can see how many tasks wait,
        not what they contain, and cannot decide for the client.
      </PageHeader>
      <Coverage />
      <Panel title="Waiting now" flush>
        <DataTable
          caption="Tasks waiting for approval"
          rows={rows}
          rowKey={(r) => r.id}
          empty="No task is waiting in the workspaces you have read."
          columns={[
            { label: "Workspace", cell: (r) => <ClientName id={r.id} /> },
            {
              label: "Tasks waiting",
              cell: (r) => <span className="st-num">{count(r.waiting)}</span>,
            },
            {
              label: "Actions",
              end: true,
              cell: (r) => (
                <Link
                  href={`/studio/workspaces/${r.id}?tab=activity`}
                  className="st-btn"
                  data-small
                >
                  View tasks
                </Link>
              ),
            },
          ]}
        />
      </Panel>
      <Panel title="Approval history" flush>
        <Unavailable title="Decisions are not shared with staff">
          The server returns no approval records to staff.
        </Unavailable>
      </Panel>
    </>
  );
}

export function StudioSettings() {
  const plans = useLoaded(listPlans);
  return (
    <>
      <PageHeader title="Platform settings">
        Plans decide the limits a client gets when you set its contract.
      </PageHeader>
      <Panel
        title="Create or change a plan"
        note="A plan with this code is replaced. Clients already on it keep the limits they have."
      >
        <ActionForm
          buttons={[{ label: "Save plan", kind: "primary" }]}
          onDone={() => void plans.again()}
          prepare={({ text, on }) => {
            const request = must(
              newPlan(
                text("code"),
                text("name"),
                text("mailboxes") === "yes",
                { agents: text("agents"), desktops: text("desktops"), tasks: text("tasks") },
                on("active"),
              ),
            );
            return {
              confirm: {
                title: `Save the plan "${text("code").trim()}"?`,
                impact: [
                  "If a plan with this code exists, all its values are replaced.",
                  limitsText(request.body),
                  request.body.active
                    ? "It can be given to clients."
                    : "It can no longer be given to clients.",
                ],
                action: "Save plan",
              },
              run: async () => {
                await savePlan(request);
                return `Saved the plan ${request.body.name}.`;
              },
            };
          }}
        >
          <Field label="Code" hint="Lowercase, like growth.">
            <input name="code" required maxLength={50} spellCheck={false} className="st-input" />
          </Field>
          <Field label="Name">
            <input name="name" required maxLength={100} className="st-input" />
          </Field>
          <MailboxChoice />
          <Field label="Most active agents" hint="Empty means no limit.">
            <input name="agents" inputMode="numeric" className="st-input" />
          </Field>
          <Field label="Most desktops" hint="Empty means no limit.">
            <input name="desktops" inputMode="numeric" className="st-input" />
          </Field>
          <Field label="Most tasks at once" hint="Empty means no limit.">
            <input name="tasks" inputMode="numeric" className="st-input" />
          </Field>
          <label className="st-check st-wide">
            <input name="active" type="checkbox" defaultChecked />
            Can be given to clients
          </label>
        </ActionForm>
      </Panel>
      <Panel title="Plan catalog" flush>
        {plans.data ? (
          <DataTable
            caption="Plans"
            rows={plans.data}
            rowKey={(p) => p.code}
            empty="No plans yet."
            columns={[
              { label: "Name", cell: (p) => p.name },
              { label: "Code", cell: (p) => <span className="st-id">{p.code}</span> },
              { label: "Limits", cell: (p) => limitsText(p) },
              {
                label: "Offered",
                cell: (p) => (
                  <Pill tone={p.active ? "ok" : "none"}>{p.active ? "yes" : "no longer"}</Pill>
                ),
              },
            ]}
          />
        ) : plans.at ? (
          <div className="st-body">
            <Note tone="bad">{plans.problem ?? "The plans could not be read."}</Note>
          </div>
        ) : (
          <Skeleton />
        )}
      </Panel>
      <Panel title="Other settings" flush>
        <Unavailable title="Set in the backend's environment">
          Model routes, provider keys, sign-in and storage are read when the backend starts. Studio
          cannot show or change them.
        </Unavailable>
      </Panel>
    </>
  );
}

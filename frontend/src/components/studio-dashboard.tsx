"use client";

import Link from "next/link";
import { useState, type ReactNode } from "react";

import { alerts, totals } from "../lib/api/studio-view";
import { useWorkspaceList } from "./studio-directory";
import { Status } from "./studio-monitoring";
import { HealthList } from "./studio-platform";
import { Coverage } from "./studio-picker";
import { useStudio } from "./studio-store";
import { count, Id, PageHeader, Panel, Pill, when } from "./studio-ui";
import { CreateWorkspaceButton } from "./studio-workspaces";

const DAY = new Intl.DateTimeFormat(undefined, { dateStyle: "full" });

function Metric({ label, value, note }: { label: string; value: number | null; note: string }) {
  return (
    <div>
      <dt className="st-muted st-small">{label}</dt>
      <dd data-none={value === null || undefined}>
        {value === null ? "Not available" : count(value)}
      </dd>
      <dd className="st-muted st-small">{note}</dd>
    </div>
  );
}

export function StudioDashboard() {
  const { saved, names, snapshots, monitors, platform, actions } = useStudio();
  const { list, missing, problem } = useWorkspaceList("all", 1, 0); // only its totals are used here
  const [today] = useState(() => DAY.format(new Date()));
  const read = saved.filter((s) => snapshots[s.id]).length;
  const sums = totals(Object.values(monitors));
  const scope =
    read === 0
      ? "Read a workspace to see this"
      : `In ${count(read)} ${read === 1 ? "workspace" : "workspaces"} you read`;
  const everywhere = list
    ? "On the whole platform"
    : missing
      ? "This server has no total yet"
      : (problem ?? "Reading…");
  const known = (n: number) => (read === 0 ? null : n);
  const attention = alerts(platform, monitors);

  type Entry = { key: string; at: number; text: ReactNode; tenant: string | null };
  const activity: Entry[] = [
    ...actions.map((a, i) => ({
      key: `action-${actions.length - i}`,
      at: a.at,
      tenant: a.tenant,
      text: <>You: {a.text}</>,
    })),
    ...Object.entries(monitors).flatMap(([tenant, m]) =>
      m.recent.map((t) => ({
        key: t.id,
        at: Date.parse(t.completed_at ?? t.started_at ?? t.created_at),
        tenant,
        text: (
          <span className="inline-flex flex-wrap items-center gap-x-2">
            Task <Id value={t.id} /> <Status value={t.status} />
          </span>
        ),
      })),
    ),
  ]
    .sort((a, b) => b.at - a.at)
    .slice(0, 8);

  return (
    <>
      <PageHeader title="Welcome back" actions={<CreateWorkspaceButton />}>
        {today}
      </PageHeader>
      <dl className="st-metrics">
        <Metric
          label="Total workspaces"
          value={list ? list.active + list.suspended : null}
          note={everywhere}
        />
        <Metric label="Active workspaces" value={list?.active ?? null} note={everywhere} />
        <Metric label="Agents" value={known(sums.agents)} note={scope} />
        <Metric label="Running tasks" value={known(sums.running)} note={scope} />
        <Metric label="Pending approvals" value={known(sums.approvals)} note={scope} />
        <Metric label="Tokens used" value={known(sums.input + sums.output)} note={scope} />
      </dl>
      <Coverage />
      <div className="grid items-start gap-5 xl:grid-cols-[3fr_2fr]">
        <div className="flex min-w-0 flex-col gap-5">
          <Panel
            title="Attention required"
            flush
            note="Failed checks, failed tasks, budget stops, stopped agents and approvals."
          >
            {attention.length === 0 ? (
              <p className="st-body st-muted">
                {read === 0
                  ? "Nothing from the platform checks. Workspaces have not been read yet."
                  : "Nothing needs attention in what was read."}
              </p>
            ) : (
              <ul className="st-list">
                {attention.map((a) => (
                  <li key={a.key}>
                    <Pill tone={a.tone}>{a.text}</Pill>
                    {a.tenant ? (
                      <Link
                        href={`/studio/workspaces/${a.tenant}?tab=activity`}
                        className="st-text-link st-id"
                      >
                        {names[a.tenant] ?? a.tenant.slice(0, 8)}
                      </Link>
                    ) : (
                      <Link
                        href={a.key === "stopped" ? "/studio/emergency" : "/studio/health"}
                        className="st-text-link"
                      >
                        View
                      </Link>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </Panel>
          <Panel
            title="Recent activity"
            flush
            note="Tasks in the workspaces you read, and your actions in this tab. Other staff's actions cannot be read yet."
          >
            {activity.length === 0 ? (
              <p className="st-body st-muted">No activity to show yet.</p>
            ) : (
              <ul className="st-list">
                {activity.map((e) => (
                  <li key={e.key} className="flex-wrap">
                    <span className="min-w-0 break-words">{e.text}</span>
                    <span className="st-muted st-small st-num">
                      {e.tenant ? `${names[e.tenant] ?? e.tenant.slice(0, 8)}, ` : ""}
                      {when(e.at)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </div>
        <Panel title="Platform health" flush>
          <HealthList />
        </Panel>
      </div>
    </>
  );
}

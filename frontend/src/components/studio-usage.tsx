"use client";

import { usageTotals } from "../lib/api/studio-view";
import { Coverage } from "./studio-picker";
import { useStudio } from "./studio-store";
import { ClientName, count, DataTable, PageHeader, Panel, Unavailable } from "./studio-ui";

export type UsageBar = { id: string; label: string; input: number; output: number };

/** Tokens per item, input and output side by side on one scale. The table under it carries every figure. */
export function TokenBars({ bars }: { bars: UsageBar[] }) {
  const most = Math.max(...bars.map((b) => b.input + b.output));
  if (bars.length === 0 || most <= 0)
    return <p className="st-body st-muted">No tokens have been used.</p>;
  return (
    <figure className="st-body">
      <figcaption className="st-small mb-3 flex gap-5">
        {[
          ["Input tokens", "var(--series-1)"],
          ["Output tokens", "var(--series-2)"],
        ].map(([name, color]) => (
          <span key={name} className="flex items-center gap-2">
            <i aria-hidden="true" className="size-2.5 rounded-xs" style={{ background: color }} />
            {name}
          </span>
        ))}
      </figcaption>
      <div className="st-bars">
        {bars.map((b) => {
          const width = (n: number) => `${(n / most) * 82}%`; // leaves room for the figure at the tip
          return (
            <div key={b.id} className="contents">
              <span className="st-id">{b.label}</span>
              <div
                className="st-bar"
                tabIndex={0}
                aria-label={`${b.label}: ${count(b.input)} input tokens, ${count(b.output)} output tokens`}
              >
                {b.input > 0 ? (
                  <i style={{ width: width(b.input), background: "var(--series-1)" }} />
                ) : null}
                {b.output > 0 ? (
                  <i style={{ width: width(b.output), background: "var(--series-2)" }} />
                ) : null}
                <span className="st-small st-num pl-1.5">{count(b.input + b.output)}</span>
                <span className="st-tip" aria-hidden="true">
                  {count(b.input)} input, {count(b.output)} output
                </span>
              </div>
            </div>
          );
        })}
      </div>
    </figure>
  );
}

export function StudioUsage() {
  const { monitors, names } = useStudio();
  const rows = Object.entries(monitors)
    .map(([id, m]) => ({
      id,
      ...usageTotals(m.usage),
      refused: m.errors.token_budget_exhausted ?? 0,
    }))
    .sort((a, b) => b.input + b.output - a.input - a.output);
  return (
    <>
      <PageHeader title="Usage and budgets">
        What the workspaces you have read have consumed since they were created.
      </PageHeader>
      <Coverage />
      <Panel title="Tokens by workspace" note="Actual consumption, not limits." flush>
        <TokenBars bars={rows.map((r) => ({ ...r, label: names[r.id] ?? r.id.slice(0, 8) }))} />
        {rows.length > 0 ? (
          <DataTable
            caption="Usage by workspace"
            rows={rows}
            rowKey={(r) => r.id}
            empty=""
            columns={[
              { label: "Workspace", cell: (r) => <ClientName id={r.id} /> },
              {
                label: "Input tokens",
                end: true,
                cell: (r) => <span className="st-num">{count(r.input)}</span>,
              },
              {
                label: "Output tokens",
                end: true,
                cell: (r) => <span className="st-num">{count(r.output)}</span>,
              },
              {
                label: "Task attempts",
                end: true,
                cell: (r) => <span className="st-num">{count(r.runs)}</span>,
              },
              {
                label: "Tool calls",
                end: true,
                cell: (r) => <span className="st-num">{count(r.tools)}</span>,
              },
              {
                label: "Tasks out of budget",
                end: true,
                cell: (r) => <span className="st-num">{count(r.refused)}</span>,
              },
            ]}
          />
        ) : null}
      </Panel>
      <Panel title="Configured limits" flush>
        <Unavailable title="Limits can be set but not read back">
          Set a client&apos;s limits under its Limits tab, and an agent&apos;s when you publish a
          version. The server does not return either, so Studio cannot show how close a client is to
          its limit. The only budget warning it gives is a task that has already run out.
        </Unavailable>
      </Panel>
      <Panel title="By provider and over time" flush>
        <Unavailable title="Staff get one total per category">
          The server does not split a client&apos;s usage by model provider or by day for staff, so
          there is nothing true to chart.
        </Unavailable>
      </Panel>
    </>
  );
}

/** What a customer reads about usage. No fetching here, so each state can be rendered in a test. The figures are
 * the API's own decimal strings: nothing is added up, converted or rounded here. */

import type { Part } from "./dashboard-view";
import { LoadError } from "./load-error";

export type UsageRow = {
  category:
    | "task_execution"
    | "tool_execution"
    | "external_api"
    | "model_input_tokens"
    | "model_output_tokens";
  unit: string;
  records: number;
  quantity: string;
  /** no provider-reported cost and no estimate: unknown, not zero */
  unpriced_records: number;
  costs: { basis: "actual" | "estimated"; currency: string; amount: string }[];
};

export const NO_PRICE_LIST = "Cost unavailable — no price list configured.";

const LABEL: Record<UsageRow["category"], string> = {
  model_input_tokens: "Model input tokens",
  model_output_tokens: "Model output tokens",
  task_execution: "Task attempts",
  tool_execution: "Tool calls",
  external_api: "External service use",
};

/** "120.000000" reads as "120"; text only, so no precision is lost. */
export const plain = (decimal: string): string =>
  decimal.includes(".") ? decimal.replace(/\.?0+$/, "") : decimal;

function Cost({ rows }: { rows: UsageRow[] }) {
  const priced = rows.flatMap((r) =>
    r.costs.map((c) => ({ ...c, key: `${r.category}:${r.unit}:${c.basis}:${c.currency}`, row: r })),
  );
  const unpriced = rows.reduce((n, r) => n + r.unpriced_records, 0);
  if (priced.length === 0) return <p>{NO_PRICE_LIST}</p>;
  return (
    <>
      <ul className="flex flex-col gap-1 text-sm">
        {priced.map((c) => (
          <li key={c.key} className="flex justify-between gap-3">
            <span>
              {LABEL[c.row.category]} ({c.basis === "actual" ? "charged" : "estimated"})
            </span>
            <span>
              {c.currency} {plain(c.amount)}
            </span>
          </li>
        ))}
      </ul>
      {unpriced > 0 ? (
        <p className="text-sm text-neutral-500">
          Cost is unknown for {unpriced} {unpriced === 1 ? "record" : "records"}, so these amounts
          are not your full spend.
        </p>
      ) : null}
    </>
  );
}

export function UsageView({ usage }: { usage: Part<UsageRow[]> }) {
  if (usage.state === "loading") return <p className="text-sm text-neutral-500">Loading…</p>;
  if (usage.state === "error") return <LoadError message={usage.message} />;
  const rows = usage.data;
  if (rows.length === 0)
    return (
      <p className="text-sm text-neutral-500">
        No usage has been recorded yet. It appears here after the first task.
      </p>
    );
  return (
    <>
      <section aria-labelledby="used">
        <h2 id="used" className="mb-2 font-medium">
          Used so far
        </h2>
        <ul className="flex flex-col gap-1 text-sm">
          {rows.map((r) => (
            <li
              key={`${r.category}:${r.unit}`}
              data-testid={`usage-${r.category}`}
              className="flex justify-between gap-3"
            >
              <span>{LABEL[r.category]}</span>
              <span>
                {plain(r.quantity)} {r.unit}
                {plain(r.quantity) === "1" ? "" : "s"}
              </span>
            </li>
          ))}
        </ul>
      </section>
      <section aria-labelledby="cost">
        <h2 id="cost" className="mb-2 font-medium">
          Cost
        </h2>
        <Cost rows={rows} />
      </section>
    </>
  );
}

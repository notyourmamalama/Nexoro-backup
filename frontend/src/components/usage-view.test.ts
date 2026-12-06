import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import type { Part } from "./dashboard-view";
import { NO_PRICE_LIST, UsageView, plain, type UsageRow } from "./usage-view";

const row = (over: Partial<UsageRow> = {}): UsageRow => ({
  category: "model_input_tokens",
  unit: "token",
  records: 3,
  quantity: "360.000000",
  unpriced_records: 3,
  costs: [],
  ...over,
});
const render = (usage: Part<UsageRow[]>) =>
  renderToStaticMarkup(createElement(UsageView, { usage })).replaceAll("<!-- -->", "");
const ok = (data: UsageRow[]): Part<UsageRow[]> => ({ state: "ok", data });
const money = /[$€£]|\b[A-Z]{3} ?\d|\b0\.00\b/;

describe("usage page", () => {
  it("shows the figures exactly as the API reports them", () => {
    const html = render(
      ok([row(), row({ category: "model_output_tokens", quantity: "12345678901234.000000" })]),
    );
    expect(html).toContain("360 tokens");
    expect(html).toContain("12345678901234 tokens");
    expect([plain("100"), plain("1.500000"), plain("0.000000")]).toEqual(["100", "1.5", "0"]);
  });

  it("says why there is no cost, and shows no money", () => {
    const html = render(ok([row(), row({ category: "task_execution", unit: "attempt" })]));
    expect(html).toContain(NO_PRICE_LIST);
    expect(html).not.toMatch(money);
    expect(html.toLowerCase()).not.toContain("free");
  });

  it("shows only amounts the API gave, and says when they are not the whole spend", () => {
    const html = render(
      ok([
        row({
          unpriced_records: 0,
          costs: [{ basis: "estimated", currency: "USD", amount: "0.0012300000" }],
        }),
        row({ category: "tool_execution", unit: "call", quantity: "1", unpriced_records: 1 }),
      ]),
    );
    expect(html).toContain("USD 0.00123");
    expect(html).toContain(
      "Cost is unknown for 1 record, so these amounts are not your full spend.",
    );
    expect(html).toContain("1 call<");
    expect(html).not.toContain(NO_PRICE_LIST);
  });

  it("has an empty state with no figures and no money", () => {
    const html = render(ok([]));
    expect(html).toContain("No usage has been recorded yet.");
    expect(html).not.toMatch(money);
  });

  it("shows loading without claiming there is nothing", () => {
    const html = render({ state: "loading" });
    expect(html).toContain("Loading…");
    expect(html).not.toContain("No usage");
  });

  it("shows a failure and no figures", () => {
    const html = render({ state: "error", message: "Could not load your usage." });
    expect(html).toContain("Could not load your usage.");
    expect(html).not.toContain("tokens");
    expect(html).not.toContain(NO_PRICE_LIST);
  });
});

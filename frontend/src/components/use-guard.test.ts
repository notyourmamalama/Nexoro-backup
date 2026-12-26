import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SecondStepError, SignedOutError } from "../lib/api/client";
import { useGuard } from "./use-guard";

afterEach(() => vi.unstubAllGlobals());

describe("a page that finds the session ended", () => {
  it("forgets it and leaves with a full page load, showing no message", () => {
    const replace = vi.fn();
    const removeItem = vi.fn();
    vi.stubGlobal("window", { location: { replace }, sessionStorage: { removeItem } });
    const said: (string | null)[] = [];
    function Page() {
      const { explain } = useGuard();
      said.push(explain(new SignedOutError(), "fallback"), explain(new Error("No."), "fallback"));
      return null;
    }
    renderToStaticMarkup(createElement(Page));
    expect(said).toEqual([null, "No."]);
    expect(removeItem).toHaveBeenCalledWith("nexoro.session");
    expect(replace).toHaveBeenCalledWith("/login");
  });

  it("keeps the session when only the second step is missing", () => {
    const replace = vi.fn();
    const removeItem = vi.fn();
    vi.stubGlobal("window", { location: { replace }, sessionStorage: { removeItem } });
    let said: string | null = "unset";
    function Page() {
      said = useGuard().explain(new SecondStepError(), "fallback");
      return null;
    }
    renderToStaticMarkup(createElement(Page));
    expect([said, removeItem.mock.calls, replace.mock.calls]).toEqual([null, [], []]);
  });
});

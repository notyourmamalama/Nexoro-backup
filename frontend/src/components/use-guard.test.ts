import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SignedOutError } from "../lib/api/client";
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
});

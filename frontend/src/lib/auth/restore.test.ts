import { describe, expect, it, vi } from "vitest";

import { guardRestore } from "./restore";

function browser() {
  const listeners = new Map<string, (e: { persisted: boolean }) => void>();
  const reload = vi.fn();
  const root = { style: { visibility: "" } };
  const win = {
    addEventListener: (type: string, f: never) => listeners.set(type, f),
    removeEventListener: (type: string) => listeners.delete(type),
    location: { reload },
    document: { documentElement: root },
  };
  const fire = (type: string, persisted: boolean) => listeners.get(type)?.({ persisted });
  return { win: win as unknown as Window, fire, reload, root, listeners };
}

describe("a page kept by the browser for Back and Forward", () => {
  it("is hidden when put away and loaded afresh when brought back", () => {
    const { win, fire, reload, root } = browser();
    guardRestore(win);
    fire("pagehide", true);
    expect(root.style.visibility).toBe("hidden");
    fire("pageshow", true);
    expect(reload).toHaveBeenCalled();
  });

  it("is left alone on an ordinary load, and the listeners can be removed", () => {
    const { win, fire, reload, root, listeners } = browser();
    const stop = guardRestore(win);
    fire("pagehide", false);
    fire("pageshow", false);
    expect(root.style.visibility).toBe("");
    expect(reload).not.toHaveBeenCalled();
    stop();
    expect(listeners.size).toBe(0);
  });
});

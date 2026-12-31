import { describe, expect, it } from "vitest";

import { dotAt, refusal, timeLeft } from "./control-view";
import { activityRows } from "./task-view";

describe("a click on the picture", () => {
  const screen = { width: 1024, height: 768 };

  it("lands on the same dot of the real screen, whatever size it is shown in", () => {
    const half = { left: 100, top: 50, width: 512, height: 384 };
    expect(dotAt(half, screen, { x: 100, y: 50 })).toEqual({ x: 0, y: 0 });
    expect(dotAt(half, screen, { x: 356, y: 242 })).toEqual({ x: 512, y: 384 });
    expect(dotAt(half, screen, { x: 611.9, y: 433.9 })).toEqual({ x: 1023, y: 767 });
    expect(dotAt(half, screen, { x: 612, y: 434 })).toBeNull();
  });

  it("does nothing on the bars beside or above a fitted picture", () => {
    const wide = { left: 0, top: 0, width: 712, height: 384 }; // 100 wide bars
    expect(dotAt(wide, screen, { x: 99, y: 10 })).toBeNull();
    expect(dotAt(wide, screen, { x: 100, y: 0 })).toEqual({ x: 0, y: 0 });
    expect(dotAt(wide, screen, { x: 613, y: 10 })).toBeNull();
    const tall = { left: 0, top: 0, width: 512, height: 584 };
    expect(dotAt(tall, screen, { x: 5, y: 99 })).toBeNull();
    expect(dotAt(tall, screen, { x: 0, y: 100 })).toEqual({ x: 0, y: 0 });
  });

  it("does nothing before the picture has a size", () => {
    const box = { left: 0, top: 0, width: 10, height: 10 };
    expect(dotAt(box, { width: 0, height: 0 }, { x: 1, y: 1 })).toBeNull();
    expect(dotAt({ ...box, width: 0 }, screen, { x: 0, y: 0 })).toBeNull();
  });
});

it("says how long is left, never more than there is", () => {
  const now = Date.parse("2026-12-31T10:00:00Z");
  expect(timeLeft("2026-12-31T10:14:59Z", now)).toBe("14 minutes");
  expect(timeLeft("2026-12-31T10:01:30Z", now)).toBe("1 minute");
  expect(timeLeft("2026-12-31T10:00:30Z", now)).toBe("less than a minute");
  expect(timeLeft(null, now)).toBe("less than a minute");
});

it("explains a refusal it knows, and leaves the rest to the caller", () => {
  expect(refusal("password_field_refused")).toMatch(/password/i);
  expect(refusal("something_new")).toBeNull();
  expect(refusal(null)).toBeNull();
});

it("tells the history of a takeover without the typed text", () => {
  const row = (seq: number, type: string, data: Record<string, string> = {}) => ({
    seq,
    task_id: "t",
    type,
    agent_id: null,
    data,
    created_at: "2026-12-31T10:00:00Z",
  });
  const rows = activityRows([
    row(1, "task.paused"),
    row(2, "control.action", { do: "click", x: "5", y: "6" }),
    row(3, "control.action", { do: "type", characters: "12" }),
    row(4, "control.action", { do: "scroll", direction: "down" }),
    row(5, "control.action", { do: "new" }),
  ]);
  expect(rows.map((r) => r.what)).toEqual([
    "Paused by a person",
    "A person clicked at 5, 6",
    "A person typed 12 characters",
    "A person scrolled down",
    "A person used the computer",
  ]);
});

import { describe, expect, it } from "vitest";

import { outcomeText, recordable, settled, type DraftOutcome } from "./draft-view";

const o = (outcome: DraftOutcome["outcome"], reason: string | null = null): DraftOutcome => ({
  outcome,
  provider_draft_id: "draft_9",
  reason,
});

describe("unresolved drafts", () => {
  it("offers to record only a proven candidate", () => {
    expect(recordable(o("candidate"))).toBe("draft_9");
    for (const other of ["recorded", "already_recorded", "not_found", "ambiguous", "refused"])
      expect(recordable(o(other as DraftOutcome["outcome"]))).toBeNull();
    expect(recordable(undefined)).toBeNull();
  });

  it("says what stays unresolved and never claims anything was sent", () => {
    expect(outcomeText(o("not_found"))).toContain("stays unresolved");
    expect(outcomeText(o("ambiguous"))).toContain("stays unresolved");
    expect(outcomeText(o("candidate"))).toContain("Nothing is recorded until");
    expect(outcomeText(o("recorded"))).toContain("Nothing was sent");
    expect(outcomeText(o("refused", "task_still_running"))).toContain("may still be running");
    expect(outcomeText(o("refused", "something_new"))).toContain("Nothing was changed");
  });

  it("treats only a recorded draft as settled", () => {
    expect(settled(o("recorded"))).toBe(true);
    expect(settled(o("already_recorded"))).toBe(true);
    expect(settled(o("not_found"))).toBe(false);
    expect(settled(o("candidate"))).toBe(false);
  });
});

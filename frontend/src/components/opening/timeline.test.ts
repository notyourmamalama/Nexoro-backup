import { describe, expect, it } from "vitest";

import { advance, TL, type Clock } from "./timeline";

function run(skipFrom: number) {
  let clock: Clock = { sky: 0, story: 0 };
  let seconds = 0;
  while (clock.story < TL.enter) {
    const next = advance(clock, 1 / 60, seconds >= skipFrom);
    expect(next.sky - clock.sky).toBeCloseTo(1 / 60); // the clouds never notice a skip
    clock = next;
    seconds += 1 / 60;
  }
  return seconds;
}

describe("the opening's clocks", () => {
  it("reach the sign-in panel in their own time, or soon after a skip", () => {
    expect(run(Infinity)).toBeCloseTo(TL.enter, 1);
    expect(run(0)).toBeLessThan(1.6);
  });

  it("carry on from where they were after the tab was hidden", () => {
    const clock = { sky: 40, story: 40 };
    const next = advance(clock, 3600, false);
    expect(next.sky - clock.sky).toBeCloseTo(0.1);
  });
});

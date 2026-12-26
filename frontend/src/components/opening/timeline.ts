/** When everything in the opening happens, in seconds. */
export const TL = {
  part: [1.12, 3.1],
  fox: [0.95, 2.45],
  letters: 1.3,
  stagger: 0.085,
  rise: 1.1,
  sweep: [2.5, 3.45],
  lamp: [3.2, 3.85],
  tag: [4, 4.22],
  tagFade: 0.5,
  leave: [5.9, 7.3], // the wordmark lifts away and the sky softens
  enter: 6.3, // the sign-in panel starts to rise
  end: 7.6,
} as const;

const SKIP_SPEED = 6;

export const clamp = (v: number, a = 0, b = 1) => Math.min(b, Math.max(a, v));
export const ramp = (t: number, a: number, b: number) => clamp((t - a) / (b - a));
export const inOut = (x: number) => x * x * x * (x * (6 * x - 15) + 10);
export const out = (x: number) => 1 - (1 - x) ** 4;

/**
 * Two clocks: `sky` drives the clouds and only ever runs at its own pace, `story` drives the wordmark. Skipping hurries
 * the story up to the hand-over, so the clouds never jump. A slow start or a hidden tab stops both, not one.
 */
export type Clock = { sky: number; story: number };

export function advance({ sky, story }: Clock, elapsed: number, skipping: boolean): Clock {
  const dt = clamp(elapsed, 0, 0.1);
  const [leave] = TL.leave;
  const next = skipping && story < leave ? Math.min(leave, story + dt * SKIP_SPEED) : story + dt;
  return { sky: sky + dt, story: next };
}

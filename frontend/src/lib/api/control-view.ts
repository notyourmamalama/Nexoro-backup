/** Using an agent's computer by hand (S7-T06): where a click lands, how long is left, what a refusal means. Pure. */

type Box = { left: number; top: number; width: number; height: number };
type Size = { width: number; height: number };

/** The dot of the picture under the pointer. The picture is fitted inside `box` with even bars beside or above it;
 * null on a bar, so a click there does nothing. */
export function dotAt(
  box: Box,
  picture: Size,
  pointer: { x: number; y: number },
): { x: number; y: number } | null {
  const scale = Math.min(box.width / picture.width, box.height / picture.height);
  if (!(scale > 0) || !Number.isFinite(scale)) return null; // nothing drawn yet
  const x = Math.floor((pointer.x - box.left - (box.width - picture.width * scale) / 2) / scale);
  const y = Math.floor((pointer.y - box.top - (box.height - picture.height * scale) / 2) / scale);
  return x >= 0 && y >= 0 && x < picture.width && y < picture.height ? { x, y } : null;
}

export function timeLeft(until: string | null, now: number): string {
  const minutes = until ? Math.floor((Date.parse(until) - now) / 60_000) : 0;
  return minutes < 1 ? "less than a minute" : minutes === 1 ? "1 minute" : `${minutes} minutes`;
}

const REFUSED: Record<string, string> = {
  password_field_refused: "Passwords cannot be typed on an agent's computer.",
  no_text_field: "Click on a text field first.",
  outside_screen: "That is outside the screen.",
  redirect_outside_policy: "That leads to a site this agent may not open.",
  session_lost: "This computer is not available any more.",
  too_soon: "The computer is busy. Try again in a moment.",
  too_many_paused: "Too many agents are paused right now. Let one continue first.",
};

/** Null when there is nothing better to say than the caller's own words. */
export const refusal = (code: string | null): string | null => (code && REFUSED[code]) || null;

"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";

import { capHeight, createSky, TAGLINE_DROP, type Sky } from "./sky";
import { advance, inOut, out, ramp, TL } from "./timeline";

const SEEN = "nexoro.opening";
const PATIENCE_MS = 3000; // signing in never waits longer than this for the sky
const SETTLED_FRAME_MS = 30; // soft, slow clouds need no more than 30 frames a second

/** Once per tab, and never in the way of someone who came from a link in an email. */
function shouldPlay(): boolean {
  if (/\/(reset|accept-invite)$/.test(window.location.pathname)) return false;
  try {
    return window.sessionStorage.getItem(SEEN) === null;
  } catch {
    return true;
  }
}

/**
 * The opening animation and, on the same sky, the sign-in panel (`children`). It sits in the sign-in layout, so moving
 * between the pages below it leaves the sky running.
 */
export function Opening({ children }: { children: ReactNode }) {
  const host = useRef<HTMLDivElement>(null);
  const tagline = useRef<HTMLParagraphElement>(null);
  const [entered, setEntered] = useState(false);

  useEffect(() => {
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    // Made here, not in the markup: Next runs this again when the page is shown again, and a used context cannot restart.
    const canvas = document.createElement("canvas");
    const words = [...tagline.current!.children] as HTMLElement[];
    let clock = { sky: 0, story: shouldPlay() ? 0 : TL.end };
    let sky: Sky | null = null;
    let last = 0;
    let frame = 0;
    let done = false;
    let stopped = false;
    let skipping = false;

    function enter() {
      if (done) return;
      done = true;
      try {
        window.sessionStorage.setItem(SEEN, "yes");
      } catch {
        // storage blocked: it plays again next time
      }
      setEntered(true);
    }

    function fit() {
      const cap = capHeight(window.innerWidth, window.innerHeight);
      tagline.current!.style.fontSize = `${Math.max(16.5, cap * 0.232)}px`;
      tagline.current!.style.top = `${window.innerHeight / 2 + cap * TAGLINE_DROP}px`;
      sky?.resize();
      sky?.draw(clock);
    }

    function render() {
      sky!.draw(clock);
      const gone = inOut(ramp(clock.story, TL.leave[0], TL.leave[0] + 0.7));
      words.forEach((word, i) => {
        const x = ramp(clock.story, TL.tag[i], TL.tag[i] + TL.tagFade);
        word.style.opacity = String(inOut(x) * (1 - gone));
        word.style.transform = calm ? "" : `translateY(${(1 - out(x)) * 0.6 - gone * 0.8}em)`;
      });
    }

    function tick(now: number) {
      const settled = clock.story >= TL.end;
      if (!settled || now - last >= SETTLED_FRAME_MS) {
        clock = advance(clock, (now - last) / 1000, skipping);
        last = now;
        render();
        if (clock.story >= TL.enter) enter();
        if (calm && settled) return; // nothing moves any more
      }
      frame = requestAnimationFrame(tick);
    }

    function giveUp(reason: unknown) {
      console.warn("The sky cannot be drawn here; showing a plain one.", reason);
      cancelAnimationFrame(frame);
      canvas.remove();
      sky = null;
      words.forEach((word) => (word.style.opacity = "0"));
      enter();
    }

    /** Before the sky is there: the panel comes in now and the sky follows behind it. */
    function goAhead() {
      if (sky) return;
      clock = { ...clock, story: TL.end };
      enter();
    }

    function skip() {
      skipping = true;
      goAhead();
    }

    async function start() {
      if (clock.story >= TL.end) goAhead();
      try {
        const made = await createSky(canvas, calm);
        if (stopped) return;
        sky = made;
        host.current!.append(canvas);
        fit();
        frame = requestAnimationFrame((first) => {
          last = first; // the set-up above is not part of the story
          tick(first);
        });
      } catch (reason) {
        if (!stopped) giveUp(reason);
      }
    }

    function skipOnKey(event: KeyboardEvent) {
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (!["Tab", "Shift"].includes(event.key)) skip();
    }

    frame = requestAnimationFrame(() => void start());
    const patience = setTimeout(goAhead, PATIENCE_MS);
    canvas.addEventListener("webglcontextlost", giveUp);
    window.addEventListener("resize", fit);
    window.addEventListener("keydown", skipOnKey);
    window.addEventListener("click", skip); // the Skip button's too
    return () => {
      stopped = true;
      clearTimeout(patience);
      cancelAnimationFrame(frame);
      canvas.removeEventListener("webglcontextlost", giveUp);
      window.removeEventListener("resize", fit);
      window.removeEventListener("keydown", skipOnKey);
      window.removeEventListener("click", skip);
      canvas.getContext("webgl2")?.getExtension("WEBGL_lose_context")?.loseContext();
      canvas.remove();
    };
  }, []);

  return (
    <div className="lg" data-entered={entered}>
      <div ref={host} className="lg-sky" aria-hidden="true" />
      <p ref={tagline} className="lg-tagline" aria-hidden="true">
        <span>Work smarter.</span> <span>Or just let Nexoro work.</span>
      </p>
      {entered ? null : (
        <button type="button" className="lg-skip">
          Skip
        </button>
      )}
      <main className="lg-main" inert={!entered}>
        <div className="lg-panel">{children}</div>
      </main>
    </div>
  );
}

"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { useOffice, usePoll } from "@/components/office-provider";
import { StopTask } from "@/components/stop-task";
import { ApiError, SignedOutError } from "@/lib/api/client";
import { dotAt, refusal, timeLeft } from "@/lib/api/control-view";
import {
  controlAction,
  getControl,
  getTaskScreen,
  pauseTask,
  resumeTask,
  takeControl,
  type ControlAction,
} from "@/lib/api/tasks";
import { isActive } from "@/lib/api/task-view";

const EVERY_MS = 3000;

/** What a working agent has on its desktop: a new picture every few seconds, each held only until the next one.
 * A person can pause the agent, and an owner can then use the computer and give it back. */
export function LiveScreen({
  tenantId,
  taskId,
  onSignedOut,
}: {
  tenantId: string;
  taskId: string;
  onSignedOut: () => void;
}) {
  const [shot, setShot] = useState<{ url: string; at: string } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [off, setOff] = useState(false);
  const acts = useRef(0); // a picture asked for before an action never replaces the one after it
  const signedOut = useRef(onSignedOut);
  useEffect(() => {
    signedOut.current = onSignedOut;
  });

  useEffect(
    () => () => {
      if (shot) URL.revokeObjectURL(shot.url);
    },
    [shot],
  );

  const show = useCallback((picture: Blob) => {
    setShot({ url: URL.createObjectURL(picture), at: new Date().toLocaleTimeString() });
    setProblem(null);
  }, []);

  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      if (!document.hidden) {
        const before = acts.current;
        try {
          const picture = await getTaskScreen(tenantId, taskId);
          if (stop) return;
          if (before === acts.current) show(picture);
        } catch (e) {
          if (stop) return;
          if (e instanceof SignedOutError) return signedOut.current();
          const code = e instanceof ApiError ? e.code : null;
          if (code === "screen_view_off") return setOff(true); // this deployment shows no screens
          if (code !== "too_soon") {
            setShot(null); // never an old picture that looks live
            setProblem("The screen cannot be shown right now. Trying again…");
          } // too_soon: the agent is in the middle of an action, so the last picture stays
        }
      }
      timer = setTimeout(tick, EVERY_MS);
    };
    void tick();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [tenantId, taskId, show]);

  // ---------------------------------------------------------------- a person pauses it or takes over

  const { me } = useOffice();
  const [pausing, setPausing] = useState(false);
  const [asked, setAsked] = useState(0); // reads the state again right after a button
  const readControl = useCallback(async () => {
    void asked;
    const state = await getControl(tenantId, taskId);
    if (state.status === "paused") setPausing(false);
    return { ...state, left: timeLeft(state.until, Date.now()) };
  }, [tenantId, taskId, asked]);
  const control = usePoll(readControl, "", EVERY_MS, { on: !off, keep: true });
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);

  /** One button or click at a time. True when it was done. */
  async function run(work: () => Promise<unknown>): Promise<boolean> {
    if (busy) return false;
    setBusy(true);
    setRefused(null);
    try {
      await work();
      return true;
    } catch (e) {
      if (e instanceof SignedOutError) signedOut.current();
      else
        setRefused(
          refusal(e instanceof ApiError ? e.code : null) ?? "That did not work. Please try again.",
        );
      return false;
    } finally {
      setBusy(false);
      setAsked((n) => n + 1);
    }
  }
  const act = (action: ControlAction) =>
    run(async () => {
      acts.current += 1;
      show(await controlAction(tenantId, taskId, action));
    });

  if (off) return <ScreenFrame>Screens are not switched on here yet.</ScreenFrame>;

  const role = me?.memberships.find((m) => m.tenant_id === tenantId)?.role;
  const state = control.state === "ok" ? control.data : null;
  const paused = state?.status === "paused";
  const mine = paused && me !== null && state.controller === me.user_id;
  const taken = paused && state.controller !== null && !mine;

  return (
    <>
      {!shot ? (
        <ScreenFrame>{problem ?? "Opening the screen…"}</ScreenFrame>
      ) : (
        <button
          type="button"
          aria-label={mine ? "The agent's screen: click where you want" : "Show it full size"}
          onClick={(e) => {
            if (!mine) return void e.currentTarget.requestFullscreen();
            const img = e.currentTarget.querySelector("img");
            if (!img || e.detail === 0) return; // a key press on the button points nowhere
            const dot = dotAt(
              img.getBoundingClientRect(),
              { width: img.naturalWidth, height: img.naturalHeight },
              { x: e.clientX, y: e.clientY },
            );
            if (dot) void act({ do: "click", ...dot });
            else if (!busy) setRefused("Click inside the picture.");
          }}
          className={`${FRAME} overflow-hidden ${
            mine
              ? `ring-4 ring-amber-400 ${busy ? "cursor-progress" : "cursor-pointer"}`
              : "cursor-zoom-in"
          }`}
        >
          {/* eslint-disable-next-line @next/next/no-img-element -- a private, in-memory picture */}
          <img
            src={shot.url}
            alt="What the agent has on its screen"
            draggable={false}
            className="size-full object-contain"
          />
        </button>
      )}

      {mine ? <Keyboard busy={busy} act={act} /> : null}

      <div className="mt-2 flex flex-wrap items-center justify-center gap-x-3 gap-y-2 text-xs text-(--muted)">
        <p role={paused || pausing ? "status" : undefined}>
          {mine && busy
            ? "Working on the agent's computer. Wait for the new picture before you go on."
            : mine
              ? `You are in control. Give it back within ${state.left}, or the task stops.`
              : paused
                ? `${taken ? "Another owner is using this computer." : "Paused."} It stops if it does not continue within ${state.left}.`
                : pausing
                  ? "Pausing. The agent first finishes what it is doing…"
                  : shot
                    ? `Picture from ${shot.at}. A new one comes every few seconds; no picture is kept.`
                    : ""}
        </p>
        {role !== "owner" && role !== "member" ? null : state?.status === "running" && !pausing ? (
          <Button
            busy={busy}
            onClick={async () => setPausing(await run(() => pauseTask(tenantId, taskId)))}
          >
            Pause
          </Button>
        ) : paused && !taken ? (
          <>
            {role === "owner" && !mine ? (
              <Button busy={busy} onClick={() => run(() => takeControl(tenantId, taskId))}>
                Take control
              </Button>
            ) : null}
            <Button busy={busy} onClick={() => run(() => resumeTask(tenantId, taskId))}>
              {mine ? "Give it back" : "Continue"}
            </Button>
          </>
        ) : null}
        {state && isActive(state.status) ? <StopTask tenantId={tenantId} taskId={taskId} /> : null}
      </div>
      {refused ? (
        <p role="alert" className="mt-1 text-center text-xs text-red-700 dark:text-red-400">
          {refused}
        </p>
      ) : null}
    </>
  );
}

/** Typing and keys go through here: a picture has no keyboard of its own. */
function Keyboard({
  busy,
  act,
}: {
  busy: boolean;
  act: (action: ControlAction) => Promise<boolean>;
}) {
  const [text, setText] = useState("");
  return (
    <>
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          if (text && (await act({ do: "type", text }))) setText("");
        }}
        className="mt-3 flex flex-wrap gap-2"
      >
        <input
          value={text}
          onChange={(e) => setText(e.target.value)}
          maxLength={1000}
          autoComplete="off"
          aria-label="Text to type on the agent's computer"
          placeholder="Click a field above, then type here…"
          className="min-w-40 flex-1 rounded-xl border border-(--line) bg-(--surface) px-3 py-2 text-sm"
        />
        <Button type="submit" busy={busy || !text}>
          Type it
        </Button>
        {(["Enter", "Tab", "Backspace"] as const).map((key) => (
          <Button key={key} busy={busy} onClick={() => act({ do: "key", key })}>
            {key}
          </Button>
        ))}
        {(["up", "down"] as const).map((direction) => (
          <Button key={direction} busy={busy} onClick={() => act({ do: "scroll", direction })}>
            Scroll {direction}
          </Button>
        ))}
      </form>
      <p className="mt-1 text-center text-xs text-(--muted)">
        The agent and its AI provider can see what you leave on this screen. Do not type secrets.
      </p>
    </>
  );
}

function Button({
  busy,
  type = "button",
  onClick,
  children,
}: {
  busy: boolean;
  type?: "button" | "submit";
  onClick?: () => unknown;
  children: React.ReactNode;
}) {
  return (
    <button
      type={type}
      disabled={busy}
      onClick={onClick}
      className="rounded-xl border border-(--line) bg-(--surface) px-3 py-2 text-xs text-(--ink) hover:border-(--accent) disabled:opacity-50"
    >
      {children}
    </button>
  );
}

const FRAME =
  "min-h-0 w-full flex-1 rounded-2xl border border-(--line) bg-(--surface) shadow-(--lift) max-lg:h-[45dvh] max-lg:flex-none";

/** The place of the screen, when there is no picture to show. */
export function ScreenFrame({ children }: { children: React.ReactNode }) {
  return (
    <div
      className={`${FRAME} grid place-items-center p-6 text-center text-sm text-(--muted)`}
      role="status"
    >
      <p className="max-w-sm">{children}</p>
    </div>
  );
}

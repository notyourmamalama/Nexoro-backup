"use client";

import { useEffect, useRef, useState } from "react";

import { ApiError, SignedOutError } from "@/lib/api/client";
import { getTaskScreen } from "@/lib/api/tasks";

const EVERY_MS = 3000;

/** What a working agent has on its desktop: a new picture every few seconds, each held only until the next one. */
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

  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      if (!document.hidden) {
        try {
          const picture = await getTaskScreen(tenantId, taskId);
          if (stop) return;
          setShot({ url: URL.createObjectURL(picture), at: new Date().toLocaleTimeString() });
          setProblem(null);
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
  }, [tenantId, taskId]);

  if (off) return <ScreenFrame>Screens are not switched on here yet.</ScreenFrame>;
  if (!shot) return <ScreenFrame>{problem ?? "Opening the screen…"}</ScreenFrame>;
  return (
    <>
      <button
        type="button"
        aria-label="Show the screen full size"
        onClick={(e) => void e.currentTarget.requestFullscreen()}
        className={`${FRAME} cursor-zoom-in overflow-hidden`}
      >
        {/* eslint-disable-next-line @next/next/no-img-element -- a private, in-memory picture */}
        <img
          src={shot.url}
          alt="What the agent has on its screen"
          className="size-full object-contain"
        />
      </button>
      <p className="mt-2 text-center text-xs text-(--muted)">
        Picture from {shot.at}. A new one comes every few seconds; nothing is recorded.
      </p>
    </>
  );
}

const FRAME =
  "min-h-0 w-full flex-1 rounded-2xl border border-(--line) bg-(--surface) shadow-(--lift)";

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

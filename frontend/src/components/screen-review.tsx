"use client";

import { useEffect, useState } from "react";

import { screenProblem, type ComputerAction } from "../lib/api/approval-view";

/** The screen a waiting click or text applies to. The picture is held only while this is on the page. */
export function ScreenReview({
  action,
  load,
  onShown,
}: {
  action: ComputerAction;
  load: () => Promise<Blob>;
  /** true only while the picture is really on the page: approving is allowed then */
  onShown: (shown: boolean) => void;
}) {
  const [url, setUrl] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(
    () => () => {
      if (url) URL.revokeObjectURL(url);
    },
    [url],
  );

  async function show() {
    setLoading(true);
    setProblem(null);
    setUrl(null);
    onShown(false);
    try {
      setUrl(URL.createObjectURL(await load()));
    } catch (e) {
      setProblem(screenProblem(e));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="flex flex-col gap-2">
      {url ? (
        <div className="relative w-full overflow-hidden rounded-md border border-neutral-300 dark:border-neutral-700">
          {/* eslint-disable-next-line @next/next/no-img-element -- a private, in-memory picture */}
          <img
            src={url}
            alt="The agent's screen right now"
            className="block w-full"
            onLoad={() => onShown(true)}
            onError={() => {
              onShown(false);
              setUrl(null);
              setProblem("The picture could not be shown. Try again.");
            }}
          />
          {action.kind === "click" ? (
            <span
              role="img"
              aria-label="Where it will click"
              className="pointer-events-none absolute size-8 -translate-x-1/2 -translate-y-1/2 rounded-full border-4 border-red-600 ring-2 ring-white"
              style={{ left: `${action.left}%`, top: `${action.top}%` }}
            />
          ) : null}
        </div>
      ) : null}
      {problem ? (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {problem}
        </p>
      ) : null}
      <button
        type="button"
        disabled={loading}
        onClick={() => void show()}
        className="self-start rounded-md border border-neutral-400 px-3 py-1 disabled:opacity-50"
      >
        {loading ? "Loading the screen…" : url ? "Look again" : "Show the screen"}
      </button>
    </div>
  );
}

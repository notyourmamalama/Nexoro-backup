"use client";

import { createContext, useContext } from "react";

/** What "Try again" does. The workspace frame replaces it by reading everything again without leaving the page. */
export const Retry = createContext(() => window.location.reload());

/** Something could not be read: why, and a way on. `page` gives a page that has nothing else to show its heading. */
export function LoadError({
  message,
  page = false,
  onRetry,
}: {
  message: string;
  page?: boolean;
  onRetry?: () => void;
}) {
  const retry = useContext(Retry);
  return (
    <div role="alert" className="flex flex-col items-start gap-3 text-sm">
      {page ? (
        <h1 className="text-2xl font-semibold tracking-tight">This page could not be opened</h1>
      ) : null}
      <p className="text-red-700">{message}</p>
      <button
        type="button"
        onClick={onRetry ?? retry}
        className="cursor-pointer rounded-xl border border-(--line) px-4 py-2 transition-colors hover:bg-neutral-100"
      >
        Try again
      </button>
    </div>
  );
}

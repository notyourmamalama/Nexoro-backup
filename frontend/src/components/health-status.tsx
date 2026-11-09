"use client";

import { useEffect, useState } from "react";

import { fetchHealth, type HealthResponse } from "@/lib/api/health";
import { apiBaseUrl } from "@/lib/config";

type State =
  { kind: "loading" } | { kind: "ok"; data: HealthResponse } | { kind: "error"; message: string };

/** Calls the backend `/health` endpoint from the browser and shows the result. */
export function HealthStatus() {
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    const controller = new AbortController();
    fetchHealth(apiBaseUrl, { signal: controller.signal })
      .then((data) => setState({ kind: "ok", data }))
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        const message = error instanceof Error ? error.message : "Unknown error";
        setState({ kind: "error", message });
      });
    return () => controller.abort();
  }, []);

  return (
    <div role="status" aria-live="polite" className="text-sm" data-health-state={state.kind}>
      <span className="font-medium">Backend API: </span>
      {state.kind === "loading" && <span>checking…</span>}
      {state.kind === "ok" && (
        <span className="text-green-700 dark:text-green-400">
          {state.data.status} ({state.data.service} v{state.data.version})
        </span>
      )}
      {state.kind === "error" && (
        <span className="text-red-700 dark:text-red-400">unreachable — {state.message}</span>
      )}
    </div>
  );
}

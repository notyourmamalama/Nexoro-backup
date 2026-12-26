/** Client for the backend liveness endpoint (`GET /health`). */

export type HealthResponse = {
  status: "ok";
  service: string;
  version: string;
};

export function isHealthResponse(value: unknown): value is HealthResponse {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Record<string, unknown>;
  return (
    candidate.status === "ok" &&
    typeof candidate.service === "string" &&
    typeof candidate.version === "string"
  );
}

export async function fetchHealth(
  baseUrl: string,
  options: { fetchImpl?: typeof fetch; signal?: AbortSignal } = {},
): Promise<HealthResponse> {
  const doFetch = options.fetchImpl ?? globalThis.fetch.bind(globalThis);

  const response = await doFetch(`${baseUrl}/health`, {
    method: "GET",
    headers: { Accept: "application/json" },
    cache: "no-store",
    signal: options.signal,
  });
  if (!response.ok) {
    throw new Error(`Health check failed: HTTP ${response.status}`);
  }

  const body: unknown = await response.json();
  if (!isHealthResponse(body)) {
    throw new Error("Health check returned an unexpected response");
  }
  return body;
}

/** Each readiness check's name and whether it passed (`GET /ready`). The server gives no reason for a failure. */
export type Readiness = { status: "ready" | "not_ready"; checks: Record<string, boolean> };

/** A 503 is an answer too: it says which checks fail. Anything unreadable is an error, never "ready". */
export async function fetchReadiness(
  baseUrl: string,
  options: { fetchImpl?: typeof fetch } = {},
): Promise<Readiness> {
  const doFetch = options.fetchImpl ?? globalThis.fetch.bind(globalThis);
  const response = await doFetch(`${baseUrl}/ready`, {
    headers: { Accept: "application/json" },
    cache: "no-store",
  });
  if (!response.ok && response.status !== 503)
    throw new Error(`Readiness check failed: HTTP ${response.status}`);
  const body = (await response.json()) as Partial<Readiness> | null;
  const checks = body?.checks;
  if (
    (body?.status !== "ready" && body?.status !== "not_ready") ||
    typeof checks !== "object" ||
    checks === null ||
    !Object.values(checks).every((v) => typeof v === "boolean")
  )
    throw new Error("Readiness check returned an unexpected response");
  return { status: body.status, checks };
}

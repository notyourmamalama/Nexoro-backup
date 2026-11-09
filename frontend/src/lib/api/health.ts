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

import { describe, expect, it, vi } from "vitest";

import { fetchHealth, isHealthResponse } from "./health";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("fetchHealth", () => {
  it("returns the parsed health payload", async () => {
    const payload = { status: "ok", service: "nexoro-api", version: "0.1.0" };
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(payload));

    await expect(fetchHealth("http://localhost:8000", { fetchImpl })).resolves.toEqual(payload);
    expect(fetchImpl).toHaveBeenCalledWith(
      "http://localhost:8000/health",
      expect.objectContaining({ method: "GET", cache: "no-store" }),
    );
  });

  it("throws on a non-2xx status", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse({}, 503));

    await expect(fetchHealth("http://api", { fetchImpl })).rejects.toThrow("HTTP 503");
  });

  it("throws when the payload has an unexpected shape", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse({ status: "down" }));

    await expect(fetchHealth("http://api", { fetchImpl })).rejects.toThrow("unexpected response");
  });
});

describe("isHealthResponse", () => {
  it("rejects null and non-objects", () => {
    expect(isHealthResponse(null)).toBe(false);
    expect(isHealthResponse("ok")).toBe(false);
  });
});

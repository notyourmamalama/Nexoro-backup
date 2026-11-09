import { describe, expect, it } from "vitest";

import { DEFAULT_API_URL, resolveApiBaseUrl } from "./config";

describe("resolveApiBaseUrl", () => {
  it("falls back to the local default when unset or blank", () => {
    expect(resolveApiBaseUrl(undefined)).toBe(DEFAULT_API_URL);
    expect(resolveApiBaseUrl("   ")).toBe(DEFAULT_API_URL);
  });

  it("strips trailing slashes", () => {
    expect(resolveApiBaseUrl("https://api.example.com/")).toBe("https://api.example.com");
    expect(resolveApiBaseUrl("https://example.com/api//")).toBe("https://example.com/api");
  });

  it("rejects invalid URLs and non-http protocols", () => {
    expect(() => resolveApiBaseUrl("not a url")).toThrow("Invalid NEXT_PUBLIC_API_URL");
    expect(() => resolveApiBaseUrl("javascript:alert(1)")).toThrow("must use http or https");
  });
});

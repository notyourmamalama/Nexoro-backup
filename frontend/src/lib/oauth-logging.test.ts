import { logRequests } from "next/dist/server/dev/log-requests";
import { afterEach, describe, expect, it, vi } from "vitest";

import nextConfig from "../../next.config";

/** Runs Next's own request logger with this app's configuration and keeps what it prints. */
function logged(url: string): string {
  let out = "";
  vi.spyOn(process.stdout, "write").mockImplementation((chunk) => {
    out += String(chunk);
    return true;
  });
  const t = BigInt(0);
  logRequests(
    { url, method: "GET" } as never,
    { statusCode: 200 } as never,
    nextConfig.logging as never,
    t,
    t,
    undefined,
    undefined,
    undefined,
    undefined,
  );
  vi.restoreAllMocks();
  return out;
}

describe("the web server's request log", () => {
  afterEach(() => vi.restoreAllMocks());

  it("never prints the sign-in callback's code or state", () => {
    for (const url of [
      "/oauth/callback?state=SECRET-STATE&code=SECRET-CODE",
      "/oauth/callback?code=SECRET-CODE&_rsc=abc",
      "/oauth/callback?error=access_denied&state=SECRET-STATE",
    ])
      expect(logged(url)).toBe("");
  });

  it("still logs other requests", () => {
    expect(logged("/app/t1/usage")).toContain("/app/t1/usage");
  });

  it("sends no Referer from the callback page", async () => {
    const rule = (await nextConfig.headers!()).find((r) => r.source === "/oauth/callback");
    expect(rule?.headers).toContainEqual({ key: "Referrer-Policy", value: "no-referrer" });
  });

  it("lets no other website show any page inside its own", async () => {
    const rule = (await nextConfig.headers!()).find((r) => r.source === "/:path*");
    expect(rule?.headers).toEqual([
      { key: "Content-Security-Policy", value: "frame-ancestors 'none'" },
      { key: "X-Frame-Options", value: "DENY" },
    ]);
  });
});

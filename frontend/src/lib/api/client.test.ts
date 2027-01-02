import { afterEach, describe, expect, it, vi } from "vitest";

/** A browser with a stored session and a spy on full page loads. */
async function setup(expiresAt = 4_000_000_000) {
  vi.resetModules();
  const store = new Map([["nexoro.session", JSON.stringify({ accessToken: "access", expiresAt })]]);
  const replace = vi.fn();
  vi.stubGlobal("window", {
    location: { replace },
    sessionStorage: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => store.set(k, v),
      removeItem: (k: string) => store.delete(k),
    },
  });
  return { store, replace, ...(await import("./client")) };
}

const answer = (status: number) => vi.fn(async () => new Response("{}", { status }));

afterEach(() => vi.unstubAllGlobals());

// Several callers show any failure as a message of their own, so the client itself must leave the page.
describe("an ended session", () => {
  it("is forgotten and loads the sign-in page when the server refuses the token", async () => {
    const { store, replace, apiFetch, apiBlob, SignedOutError } = await setup();
    await expect(apiFetch("/x", { fetchImpl: answer(401) })).rejects.toBeInstanceOf(SignedOutError);
    expect(store.size).toBe(0);
    expect(replace).toHaveBeenCalledWith("/login");
    await expect(apiBlob("/x", { fetchImpl: answer(401) })).rejects.toBeInstanceOf(SignedOutError);
  });

  it("sends nothing and loads the sign-in page when it has expired in the browser", async () => {
    const { store, replace, apiFetch, SignedOutError } = await setup(0);
    const fetchImpl = answer(200);
    await expect(apiFetch("/x", { method: "POST", fetchImpl })).rejects.toBeInstanceOf(
      SignedOutError,
    );
    expect(fetchImpl).not.toHaveBeenCalled();
    expect(store.size).toBe(0);
    expect(replace).toHaveBeenCalledWith("/login");
  });

  it("leaves a signed-in page alone on any other refusal", async () => {
    const { store, replace, apiFetch } = await setup();
    for (const status of [403, 404, 500])
      await expect(apiFetch("/x", { fetchImpl: answer(status) })).rejects.toThrow();
    expect(store.size).toBe(1);
    expect(replace).not.toHaveBeenCalled();
  });
});

describe("a request that fails", () => {
  it("says so in words a person can use, never the browser's", async () => {
    const { apiFetch } = await setup();
    const offline = async () => {
      throw new TypeError("Failed to fetch");
    };
    await expect(apiFetch("/x", { fetchImpl: offline })).rejects.toThrow("cannot be reached");
    await expect(apiFetch("/x", { fetchImpl: answer(500) })).rejects.toThrow("on our side");
    await expect(apiFetch("/x", { fetchImpl: answer(422) })).rejects.toThrow("not accepted");
  });

  it("stays recognisable when the page itself gave up", async () => {
    const { apiFetch } = await setup();
    const gaveUp = new DOMException("stopped", "AbortError");
    const fetchImpl = async () => {
      throw gaveUp;
    };
    await expect(apiFetch("/x", { fetchImpl, signal: AbortSignal.abort() })).rejects.toBe(gaveUp);
  });
});

describe("a download and the next account", () => {
  it("sends nothing from an expired session and leaves", async () => {
    const { replace, apiBlob, SignedOutError } = await setup(0);
    const fetchImpl = answer(200);
    await expect(apiBlob("/f", { fetchImpl })).rejects.toBeInstanceOf(SignedOutError);
    expect(fetchImpl).not.toHaveBeenCalled();
    expect(replace).toHaveBeenCalledWith("/login");
  });

  it("uses only the session stored now, with browser caching off", async () => {
    const { store, apiFetch, SignedOutError } = await setup();
    const fetchImpl = vi.fn<typeof fetch>(async () => Response.json({}));
    store.delete("nexoro.session");
    await expect(apiFetch("/x", { fetchImpl })).rejects.toBeInstanceOf(SignedOutError);
    expect(fetchImpl).not.toHaveBeenCalled();
    store.set("nexoro.session", JSON.stringify({ accessToken: "b", expiresAt: 4_000_000_000 }));
    await apiFetch("/x", { fetchImpl });
    const init = fetchImpl.mock.calls[0]![1]!;
    expect(new Headers(init.headers).get("authorization")).toBe("Bearer b");
    expect(init.cache).toBe("no-store");
  });
});

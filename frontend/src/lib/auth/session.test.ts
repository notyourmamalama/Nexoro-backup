import { afterEach, describe, expect, it, vi } from "vitest";
import { inviteTokens, signInPath } from "./session";

const URL_BASE = "https://project.example";

async function setup(fetch: (url: string) => Promise<Response>, expiresAt = 4_000_000_000) {
  vi.resetModules();
  vi.stubEnv("NEXT_PUBLIC_SUPABASE_URL", URL_BASE);
  vi.stubEnv("NEXT_PUBLIC_SUPABASE_ANON_KEY", "public-key");
  const store = new Map([
    ["nexoro.session", JSON.stringify({ accessToken: "access", refreshToken: "r-a", expiresAt })],
  ]);
  const replace = vi.fn();
  vi.stubGlobal("window", {
    location: { replace },
    sessionStorage: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => store.set(k, v),
      removeItem: (k: string) => store.delete(k),
    },
  });
  const calls = vi.fn(fetch);
  vi.stubGlobal("fetch", calls);
  return { store, calls, replace, ...(await import("./session")) };
}

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("signOut", () => {
  it("ends this session at Supabase and forgets it in the browser", async () => {
    const { store, calls, signOut } = await setup(async () => new Response(null, { status: 204 }));
    await signOut();
    expect(store.size).toBe(0);
    expect(calls).toHaveBeenCalledWith(
      `${URL_BASE}/auth/v1/logout?scope=local`,
      expect.objectContaining({
        method: "POST",
        headers: { apikey: "public-key", Authorization: "Bearer access" },
      }),
    );
  });

  it("still signs the browser out when Supabase cannot be reached", async () => {
    const { store, signOut } = await setup(async () => {
      throw new TypeError("offline");
    });
    await expect(signOut()).resolves.toBe(false);
    expect(store.size).toBe(0);
  });
});

const token = (name: string) =>
  `h.${Buffer.from(JSON.stringify({ exp: 4_000_000_000, name })).toString("base64url")}.s`;
const issued = (name: string) =>
  Response.json({ access_token: token(name), refresh_token: `r-${name}` });

/** A request that is answered when the test says so. */
function held() {
  let answer!: (r: Response) => void;
  const response = new Promise<Response>((resolve) => (answer = resolve));
  return { response, answer };
}

describe("a failed sign-out", () => {
  it("is reported, never passed off as success", async () => {
    for (const status of [401, 500]) {
      const { signOut } = await setup(async () => new Response("{}", { status }));
      await expect(signOut()).resolves.toBe(false);
    }
    // expired and not refreshable: the provider never heard of this sign-out
    const expired = await setup(async () => new Response("{}", { status: 400 }), 0);
    await expect(expired.signOut()).resolves.toBe(false);
    const fine = await setup(async () => new Response(null, { status: 204 }));
    await expect(fine.signOut()).resolves.toBe(true);
    await expect(fine.signOut()).resolves.toBe(true); // nothing left to end
  });

  it("is said on the sign-in page", async () => {
    const failed = await setup(async () => new Response("{}", { status: 500 }));
    await failed.signOutAndLeave();
    const [target] = failed.replace.mock.calls[0] as [string];
    expect(failed.signOutNotice(new URL(target, URL_BASE).search)).toContain("did not confirm");
    expect(failed.signOutNotice("")).toBeNull();

    const fine = await setup(async () => new Response(null, { status: 204 }));
    await fine.signOutAndLeave();
    expect(fine.replace.mock.calls).toEqual([["/login"]]);
  });
});

describe("a sign-in that must be renewed", () => {
  const offline = async (): Promise<Response> => {
    throw new TypeError("Failed to fetch");
  };
  const status = (code: number) => async () => new Response("{}", { status: code });

  it("is kept when nobody answers, and renewed by the next try", async () => {
    for (const silent of [offline, status(429), status(503)]) {
      let answer: () => Promise<Response> = silent;
      const { store, replace, validAccessToken } = await setup(() => answer(), 0);
      const { apiFetch, SignedOutError } = await import("../api/client");
      const failed: unknown = await apiFetch("/x").catch((e: unknown) => e);
      expect(failed).not.toBeInstanceOf(SignedOutError);
      expect(store.size).toBe(1);
      expect(replace).not.toHaveBeenCalled();
      answer = async () => issued("a2");
      await expect(validAccessToken()).resolves.toBe(token("a2"));
    }
  });

  it("still works until it expires when nobody answers", async () => {
    const { validAccessToken } = await setup(offline, 1000);
    await expect(validAccessToken(() => 970)).resolves.toBe("access");
    await expect(validAccessToken(() => 1000)).rejects.toThrow("Could not reach");
  });

  it("ends when the sign-in service refuses it", async () => {
    for (const code of [400, 401, 403]) {
      const { store, validAccessToken } = await setup(status(code), 0);
      await expect(validAccessToken()).resolves.toBeNull();
      expect(store.size).toBe(0);
    }
  });

  it("can be ended by the person without an answer", async () => {
    const { store, signOut } = await setup(offline, 0);
    await expect(signOut()).resolves.toBe(false);
    expect(store.size).toBe(0);
  });
});

it("a password is called wrong only when the sign-in service says so", async () => {
  const wrong = await setup(async () => new Response("{}", { status: 400 }));
  await expect(wrong.signInWithPassword("a@b.test", "x")).rejects.toThrow("not correct");
  const down = await setup(async () => new Response("{}", { status: 500 }));
  await expect(down.signInWithPassword("a@b.test", "x")).rejects.toThrow("could not answer");
});

describe("requests still running at sign-out or account switch", () => {
  it("cannot put the old session back when its refresh answers late", async () => {
    const refresh = held();
    const { store, validAccessToken, clearSession } = await setup(() => refresh.response, 0);
    const pending = validAccessToken();
    clearSession();
    refresh.answer(issued("a2"));
    await expect(pending).resolves.toBeNull();
    expect(store.size).toBe(0);
  });

  it("cannot replace or remove the next account's session", async () => {
    for (const late of [issued("a2"), new Response("{}", { status: 400 })]) {
      const refresh = held();
      const { store, validAccessToken, signInWithPassword } = await setup(
        (url) => (url.includes("refresh_token") ? refresh.response : Promise.resolve(issued("b"))),
        0,
      );
      const pending = validAccessToken();
      await signInWithPassword("b@example.test", "x");
      refresh.answer(late);
      await pending;
      expect(JSON.parse(store.get("nexoro.session")!).refreshToken).toBe("r-b");
    }
  });

  it("do not leave the page before the provider has answered the sign-out", async () => {
    const logout = held();
    const { calls, replace, signOut, goToSignIn } = await setup(() => logout.response);
    const first = signOut();
    const second = signOut(); // a second click
    const { apiFetch } = await import("../api/client");
    await apiFetch("/x").catch(() => {}); // the dashboard poll, finding no session
    expect(replace).not.toHaveBeenCalled();
    logout.answer(new Response("{}", { status: 500 }));
    await expect(Promise.all([first, second])).resolves.toEqual([false, false]);
    expect(calls).toHaveBeenCalledTimes(1);
    goToSignIn();
    expect(replace).toHaveBeenCalledWith("/login");
  });
});

describe("inviteTokens", () => {
  it("reads the tokens of an invitation link", () => {
    expect(inviteTokens("#access_token=a.b.c&refresh_token=r&type=invite")).toEqual({
      accessToken: "a.b.c",
      refreshToken: "r",
    });
  });

  it("calls an error link expired and anything else nothing", () => {
    expect(inviteTokens("#error=access_denied&error_code=otp_expired")).toBe("expired");
    expect(inviteTokens("#access_token=a&type=recovery")).toBeNull();
    expect(inviteTokens("")).toBeNull();
  });
});

describe("the password reset", () => {
  it("asks Supabase for a link back to the page that sets the password", async () => {
    const { calls, requestPasswordReset } = await setup(async () => Response.json({}));
    await requestPasswordReset("a@example.test", "https://app.example/login/reset");
    expect(calls).toHaveBeenCalledWith(
      `${URL_BASE}/auth/v1/recover?redirect_to=https%3A%2F%2Fapp.example%2Flogin%2Freset`,
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ email: "a@example.test" }), // never in the address
      }),
    );
  });

  it("says when the link could not be sent", async () => {
    const limited = await setup(async () => new Response("{}", { status: 429 }));
    await expect(limited.requestPasswordReset("a@b.test", "x")).rejects.toThrow("Too many");
    const failed = await setup(async () => new Response("{}", { status: 500 }));
    await expect(failed.requestPasswordReset("a@b.test", "x")).rejects.toThrow("could not be sent");
    const offline = await setup(async () => {
      throw new TypeError("offline");
    });
    await expect(offline.requestPasswordReset("a@b.test", "x")).rejects.toThrow("Could not reach");
  });

  it("takes the tokens of a reset link only, not those of an invitation", () => {
    const tokens = { accessToken: "a", refreshToken: null };
    expect(inviteTokens("#access_token=a&type=recovery", "recovery")).toEqual(tokens);
    expect(inviteTokens("#access_token=a&type=invite", "recovery")).toBeNull();
  });
});

describe("the sign-in page to return to", () => {
  it("is Studio's own for Studio pages and the client's for every other", () => {
    for (const path of ["/studio", "/studio/health", "/login/studio"])
      expect(signInPath(path)).toBe("/login/studio");
    for (const path of ["/", "/app/t1", "/login", "/studios", "/app/studio"])
      expect(signInPath(path)).toBe("/login");
  });

  it("is where a sign-out from Studio ends", async () => {
    const { replace, signOutAndLeave } = await setup(
      async () => new Response("{}", { status: 500 }),
    );
    (window.location as { pathname: string }).pathname = "/studio/health";
    await signOutAndLeave();
    expect(replace).toHaveBeenCalledWith("/login/studio?signout=unconfirmed");
  });
});

import { afterEach, describe, expect, it, vi } from "vitest";

const BASE = "https://project.example";
const issued = { access_token: `h.${btoa('{"exp":4000000000}')}.s`, refresh_token: "r-2" };

type Answer = Response | ((body: unknown) => Response);

/** Answers by "METHOD path" and records what was asked, in order. */
async function setup(answers: Record<string, Answer>) {
  vi.resetModules();
  vi.stubEnv("NEXT_PUBLIC_SUPABASE_URL", BASE);
  vi.stubEnv("NEXT_PUBLIC_SUPABASE_ANON_KEY", "public-key");
  const store = new Map<string, string>();
  const replace = vi.fn();
  vi.stubGlobal("window", {
    location: { replace, pathname: "/studio/health" },
    sessionStorage: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => store.set(k, v),
      removeItem: (k: string) => store.delete(k),
    },
  });
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const key = `${init.method ?? "GET"} ${url.replace(`${BASE}/auth/v1`, "")}`;
    asked.push(key);
    const answer = answers[key];
    if (!answer) throw new Error(`unexpected call: ${key}`);
    return typeof answer === "function"
      ? answer(init.body ? JSON.parse(init.body as string) : null)
      : answer.clone();
  });
  return { store, replace, asked, ...(await import("./session")) };
}

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

const working = { id: "f-1", factor_type: "totp", status: "verified" };
const abandoned = { id: "f-0", factor_type: "totp", status: "unverified" };

describe("signing in with a password", () => {
  it("says when the account has a working authenticator", async () => {
    const answer = (factors?: unknown) => ({
      "POST /token?grant_type=password": Response.json({ ...issued, user: { factors } }),
    });
    for (const [factors, wanted] of [
      [[working], true],
      [[abandoned], false],
      [undefined, false],
    ] as const) {
      const { signInWithPassword } = await setup(answer(factors));
      await expect(signInWithPassword("a@example.test", "x")).resolves.toBe(wanted);
    }
  });
});

describe("the second step", () => {
  it("asks for a code only, once an authenticator works", async () => {
    const { asked, openSecondStep } = await setup({
      "GET /user": Response.json({ factors: [abandoned, working] }),
    });
    await expect(openSecondStep("t")).resolves.toEqual({ factorId: "f-1", setup: null });
    expect(asked).toEqual(["GET /user"]); // the working one is never touched
  });

  it("starts the setup afresh when an earlier one was not finished", async () => {
    const { asked, openSecondStep } = await setup({
      "GET /user": Response.json({ factors: [abandoned] }),
      "DELETE /factors/f-0": Response.json({ id: "f-0" }),
      "POST /factors": (body) => {
        expect(body).toMatchObject({ factor_type: "totp" });
        return Response.json({ id: "f-2", totp: { qr_code: "<svg/>", secret: "ABC", uri: "u" } });
      },
    });
    await expect(openSecondStep("t")).resolves.toEqual({
      factorId: "f-2",
      setup: { qr: "data:image/svg+xml;utf8,%3Csvg%2F%3E", key: "ABC" },
    });
    expect(asked).toEqual(["GET /user", "DELETE /factors/f-0", "POST /factors"]);
  });

  it("turns a right code into new tokens without keeping them", async () => {
    const { store, sendCode } = await setup({
      "POST /factors/f-1/challenge": Response.json({ id: "c-1" }),
      "POST /factors/f-1/verify": (body) => {
        expect(body).toEqual({ challenge_id: "c-1", code: "123456" });
        return Response.json(issued);
      },
    });
    await expect(sendCode("t", "f-1", "123456")).resolves.toEqual({
      accessToken: issued.access_token,
      refreshToken: "r-2",
    });
    expect(store.size).toBe(0);
  });

  it("says why a code was refused", async () => {
    for (const [status, text] of [
      [422, "not accepted"],
      [429, "Too many"],
      [500, "Please try again"],
    ] as const) {
      const { sendCode } = await setup({
        "POST /factors/f-1/challenge": Response.json({ id: "c-1" }),
        "POST /factors/f-1/verify": new Response("{}", { status }),
      });
      await expect(sendCode("t", "f-1", "000000")).rejects.toThrow(text);
    }
  });
});

describe("a new password on an account with an authenticator", () => {
  it("asks for the code first, and only then", async () => {
    const refused = (error_code: string) => ({
      "PUT /user": Response.json({ error_code }, { status: 401 }),
    });
    const needs = await setup(refused("insufficient_aal"));
    await expect(needs.acceptInvite("t", null, "new")).rejects.toBeInstanceOf(
      needs.CodeNeededError,
    );
    const other = await setup(refused("bad_jwt"));
    const error: unknown = await other.acceptInvite("t", null, "new").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(other.SignInError);
    expect(error).not.toBeInstanceOf(other.CodeNeededError);
  });
});

describe("an API answer that asks for the second step", () => {
  it("keeps the session and opens the code step of the right sign-in page", async () => {
    const { store, replace, signInWithPassword } = await setup({
      "POST /token?grant_type=password": Response.json(issued),
    });
    await signInWithPassword("a@example.test", "x");
    const { apiFetch, SecondStepError, ApiError } = await import("../api/client");
    const answer = (detail: string) => async () => Response.json({ detail }, { status: 403 });
    await expect(apiFetch("/x", { fetchImpl: answer("mfa_required") })).rejects.toBeInstanceOf(
      SecondStepError,
    );
    expect(replace.mock.calls).toEqual([["/login/studio?step=code"]]);
    expect(store.size).toBe(1);
    await expect(apiFetch("/x", { fetchImpl: answer("Forbidden") })).rejects.toBeInstanceOf(
      ApiError,
    );
    expect(replace).toHaveBeenCalledTimes(1);
  });
});

describe("the address that opens the code step", () => {
  it("does so only while there is a session to complete", async () => {
    const { store, codeAsked, signInWithPassword } = await setup({
      "POST /token?grant_type=password": Response.json(issued),
    });
    expect(codeAsked("?step=code")).toBe(false);
    await signInWithPassword("a@example.test", "x");
    expect(store.size).toBe(1);
    expect(codeAsked("?step=code")).toBe(true);
    expect(codeAsked("")).toBe(false);
  });
});

describe("the person's own account", () => {
  const signedIn = { "POST /token?grant_type=password": Response.json(issued) };
  const open = async (answers: Record<string, Answer>) => {
    const all = await setup({ ...signedIn, ...answers });
    await all.signInWithPassword("a@example.test", "x");
    return all;
  };

  it("changes the password only with the current one, and says why it was refused", async () => {
    const fine = await open({
      "PUT /user": (body) => {
        expect(body).toEqual({ password: "new-one", current_password: "old" });
        return Response.json({ id: "u" });
      },
    });
    await fine.changePassword("old", "new-one");
    expect(fine.store.size).toBe(1); // still signed in here
    for (const [code, said] of [
      ["current_password_invalid", "current password is not correct"],
      ["same_password", "the same"],
      ["weak_password", "too easy"],
      ["insufficient_aal", "with your code"],
      ["something_new", "was not changed"],
    ]) {
      const { changePassword } = await open({
        "PUT /user": Response.json({ error_code: code }, { status: 400 }),
      });
      await expect(changePassword("old", "new-one")).rejects.toThrow(said);
    }
  });

  it("signs out everywhere, and stays signed in when that was not confirmed", async () => {
    const path = "POST /logout?scope=global";
    const fine = await open({ [path]: new Response(null, { status: 204 }) });
    await fine.signOutEverywhere();
    expect(fine.store.size).toBe(0);
    const failed = await open({ [path]: new Response("{}", { status: 400 }) });
    await expect(failed.signOutEverywhere()).rejects.toThrow("did not confirm");
    expect(failed.store.size).toBe(1);
  });

  it("knows how long a token already handed out keeps working", async () => {
    const times = btoa(JSON.stringify({ iat: 4_000_000_000 - 900, exp: 4_000_000_000 }));
    const { sessionMinutes, signInWithPassword } = await setup({
      "POST /token?grant_type=password": Response.json({ access_token: `h.${times}.s` }),
    });
    expect(sessionMinutes()).toBe(60);
    await signInWithPassword("a@example.test", "x");
    expect(sessionMinutes()).toBe(15);
  });
});

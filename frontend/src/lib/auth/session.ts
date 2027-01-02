/**
 * The browser session: a bearer token for the Nexoro API.
 *
 * The token lives in sessionStorage (gone when the tab closes) and is only ever sent to the API.
 * `supabase` mode signs in with email and password against the project's public auth endpoint and
 * refreshes the token shortly before it expires; `dev` mode asks the local development issuer.
 */

import { authMode, devAuthUrl, supabaseAnonKey, supabaseUrl } from "../config"; // relative: the unit tests resolve no aliases

export type Session = { accessToken: string; refreshToken: string | null; expiresAt: number };

const KEY = "nexoro.session";
const REFRESH_MARGIN_SECONDS = 60;

export class SignInError extends Error {}
/** No answer about the session itself (offline, too many tries, a fault there), so nothing has ended. */
class NoAnswerError extends SignInError {}
/** The account has an authenticator: its code comes before this change. */
export class CodeNeededError extends SignInError {}

function jwtTimes(token: string): { exp?: unknown; iat?: unknown } {
  try {
    const payload = token.split(".")[1] ?? "";
    return JSON.parse(atob(payload.replace(/-/g, "+").replace(/_/g, "/"))) as object;
  } catch {
    return {}; // an unreadable token is treated as expiring now
  }
}

export function jwtExpiry(token: string): number {
  const { exp } = jwtTimes(token);
  return typeof exp === "number" ? exp : 0;
}

/** How long a token already handed out keeps working after its session ended; 60 is Supabase's default. */
export function sessionMinutes(): number {
  const { exp, iat } = jwtTimes(readSession()?.accessToken ?? "");
  return typeof exp === "number" && typeof iat === "number" ? Math.round((exp - iat) / 60) : 60;
}

export function readSession(): Session | null {
  try {
    const raw = window.sessionStorage.getItem(KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<Session>;
    if (typeof parsed.accessToken !== "string" || typeof parsed.expiresAt !== "number") return null;
    return {
      accessToken: parsed.accessToken,
      refreshToken: parsed.refreshToken ?? null,
      expiresAt: parsed.expiresAt,
    };
  } catch {
    return null;
  }
}

function store(session: Session): Session {
  try {
    window.sessionStorage.setItem(KEY, JSON.stringify(session));
  } catch {
    // storage blocked: the session lasts until this page is closed
  }
  return session;
}

export function clearSession(): void {
  try {
    window.sessionStorage.removeItem(KEY);
  } catch {
    // nothing stored
  }
}

let leaving: Promise<boolean> | null = null; // a sign-out still waiting for the provider

/** Studio pages return to Studio's own sign-in page. Which page it is grants nothing: the API decides who is staff. */
export function signInPath(path: string): string {
  return /^(\/login)?\/studio(\/|$)/.test(path) ? "/login/studio" : "/login";
}

/** A full load of the sign-in page, so nothing of this account stays in memory; a sign-out in progress leaves it to its caller. */
export function goToSignIn(): void {
  const page = globalThis.window?.location;
  if (!leaving) page?.replace(signInPath(page.pathname));
}

/** The API wants the second sign-in step: keeps the session and opens the code step, which completes it. */
export function goToSecondStep(): void {
  const page = globalThis.window?.location;
  if (!leaving) page?.replace(`${signInPath(page.pathname)}?step=code`);
}

export function codeAsked(search: string): boolean {
  return new URLSearchParams(search).get("step") === "code" && readSession() !== null;
}

/**
 * The person's own sign-out: forgets the session here and ends it at Supabase (this session only), so its refresh
 * token stops working. An access token already issued stays valid until it expires. False means this browser is
 * signed out but Supabase did not confirm that the session ended.
 */
export function signOut(): Promise<boolean> {
  leaving ??= endSession().finally(() => (leaving = null));
  return leaving;
}

async function endSession(): Promise<boolean> {
  const hadSession = readSession() !== null;
  const token = await validAccessToken().catch(() => null); // an expired token could not end its own session
  clearSession();
  if (authMode !== "supabase" || !hadSession) return true;
  if (!token || !supabaseUrl || !supabaseAnonKey) return false;
  try {
    const response = await fetch(`${supabaseUrl}/auth/v1/logout?scope=local`, {
      method: "POST",
      headers: { apikey: supabaseAnonKey, Authorization: `Bearer ${token}` },
      keepalive: true, // finishes even if the tab is closed meanwhile
      signal: AbortSignal.timeout(5000),
    });
    return response.ok;
  } catch {
    return false;
  }
}

/** The Sign out button: the sign-in page says so when the provider did not confirm. */
export async function signOutAndLeave(): Promise<void> {
  const confirmed = await signOut();
  const page = signInPath(window.location.pathname);
  window.location.replace(confirmed ? page : `${page}?signout=unconfirmed`);
}

export function signOutNotice(search: string): string | null {
  return new URLSearchParams(search).get("signout") === "unconfirmed"
    ? "You are signed out in this browser, but the sign-in service did not confirm that it ended your session."
    : null;
}

export type Tokens = { accessToken: string; refreshToken: string | null };

export const keepTokens = (tokens: Tokens) => fromTokens(tokens.accessToken, tokens.refreshToken);

function fromTokens(accessToken: string, refreshToken: string | null): Session {
  return store({ accessToken, refreshToken, expiresAt: jwtExpiry(accessToken) });
}

/** One request to Supabase; only a refusal comes back as a response that is not ok. */
async function ask(path: string, init: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(`${supabaseUrl}/auth/v1${path}`, init);
  } catch {
    throw new NoAnswerError("Could not reach the sign-in service. Please try again.");
  }
  if (response.status === 429)
    throw new NoAnswerError("Too many tries. Please wait a few minutes and try again.");
  if (response.status >= 500)
    throw new NoAnswerError("The sign-in service could not answer. Please try again.");
  return response;
}

/** Asks Supabase for tokens; storing them is the caller's decision. */
async function supabaseToken(
  grant: "password" | "refresh_token",
  body: object,
): Promise<[string, string | null, Factor[]]> {
  if (!supabaseUrl || !supabaseAnonKey) {
    throw new SignInError("Sign-in is not configured (NEXT_PUBLIC_SUPABASE_URL / _ANON_KEY).");
  }
  const response = await ask(`/token?grant_type=${grant}`, {
    method: "POST",
    headers: { apikey: supabaseAnonKey, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new SignInError("Email or password is not correct.");
  const data = (await response.json()) as TokenAnswer & { user?: { factors?: Factor[] } };
  if (!data.access_token) throw new SignInError("Sign-in did not return a session.");
  return [data.access_token, data.refresh_token ?? null, data.user?.factors ?? []];
}

type TokenAnswer = { access_token?: string; refresh_token?: string };
type Factor = { id: string; factor_type: string; status: string };
const working = (factors: Factor[]) =>
  factors.find((f) => f.factor_type === "totp" && f.status === "verified");

/** One call to Supabase about the signed-in person's own authenticator. */
async function authCall<T>(
  token: string,
  method: string,
  path: string,
  refused: string,
  body?: object,
  codes: Record<string, string> = {},
): Promise<T> {
  if (!supabaseUrl || !supabaseAnonKey) throw new SignInError("Sign-in is not configured.");
  const response = await ask(path, {
    method,
    headers: {
      apikey: supabaseAnonKey,
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: body && JSON.stringify(body),
  });
  if (!response.ok) {
    const { error_code } = (await response.json().catch(() => ({}))) as { error_code?: string };
    throw new SignInError((error_code && codes[error_code]) || refused);
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

/** `setup` only while the account has no working authenticator: the QR code and the key to type instead. */
export type SecondStep = { factorId: string; setup: { qr: string; key: string } | null };

const EXPIRED = "Your sign-in has expired. Go back and sign in again.";

export async function openSecondStep(token: string): Promise<SecondStep> {
  const { factors = [] } = await authCall<{ factors?: Factor[] }>(token, "GET", "/user", EXPIRED);
  const ready = working(factors);
  if (ready) return { factorId: ready.id, setup: null };
  // A setup that was never finished cannot be shown again, so it is replaced.
  for (const { id } of factors.filter((f) => f.factor_type === "totp"))
    await authCall(token, "DELETE", `/factors/${id}`, EXPIRED);
  const made = await authCall<{ id: string; totp: { qr_code: string; secret: string } }>(
    token,
    "POST",
    "/factors",
    "The authenticator could not be set up. Please try again.",
    { factor_type: "totp", issuer: "Nexoro" },
  );
  const qr = `data:image/svg+xml;utf8,${encodeURIComponent(made.totp.qr_code)}`;
  return { factorId: made.id, setup: { qr, key: made.totp.secret } };
}

/** A right code gives new tokens that carry the second step; storing them is the caller's decision. */
export async function sendCode(token: string, factorId: string, code: string): Promise<Tokens> {
  const path = `/factors/${factorId}`;
  const challenge = await authCall<{ id: string }>(token, "POST", `${path}/challenge`, EXPIRED, {});
  const data = await authCall<TokenAnswer>(
    token,
    "POST",
    `${path}/verify`,
    "That code was not accepted. Wait for the next one and try again.",
    { challenge_id: challenge.id, code },
  );
  if (!data.access_token) throw new SignInError("Sign-in did not return a session.");
  return { accessToken: data.access_token, refreshToken: data.refresh_token ?? null };
}

async function ownToken(): Promise<string> {
  const token = await validAccessToken();
  if (!token) throw new SignInError(EXPIRED);
  return token;
}

export async function ownEmail(): Promise<string | null> {
  return (
    (await authCall<{ email?: string }>(await ownToken(), "GET", "/user", EXPIRED)).email ?? null
  );
}

/** Supabase checks the current password (a project setting) and ends the person's other sessions. */
export async function changePassword(current: string, next: string): Promise<void> {
  await authCall(
    await ownToken(),
    "PUT",
    "/user",
    "The password was not changed. Please try again.",
    { password: next, current_password: current },
    {
      current_password_invalid: "Your current password is not correct.",
      same_password: "The new password is the same as the current one.",
      weak_password: "This password is too easy to guess. Choose a longer one.",
      insufficient_aal: "Sign out, sign in again with your code, then change the password.",
    },
  );
}

/** Ends every session of this person. This browser is signed out only when Supabase confirms it, so a failure can
 * be tried again. */
export async function signOutEverywhere(): Promise<void> {
  await authCall(
    await ownToken(),
    "POST",
    "/logout?scope=global",
    "The sign-in service did not confirm it, so your devices may still be signed in. Please try again.",
  );
  clearSession();
  goToSignIn();
}

/** The tokens Supabase puts in the address fragment of an invitation or reset link, or why there are none. */
export function inviteTokens(
  hash: string,
  type: "invite" | "recovery" = "invite",
): { accessToken: string; refreshToken: string | null } | "expired" | null {
  const fragment = new URLSearchParams(hash.replace(/^#/, ""));
  if (fragment.get("error")) return "expired";
  const accessToken = fragment.get("access_token");
  return accessToken && fragment.get("type") === type
    ? { accessToken, refreshToken: fragment.get("refresh_token") }
    : null;
}

/** Asks Supabase to email a reset link. It answers the same whether or not the address has an account. */
export async function requestPasswordReset(email: string, redirectTo: string): Promise<void> {
  if (!supabaseUrl || !supabaseAnonKey) throw new SignInError("Sign-in is not configured.");
  let response: Response;
  try {
    response = await fetch(
      `${supabaseUrl}/auth/v1/recover?redirect_to=${encodeURIComponent(redirectTo)}`,
      {
        method: "POST",
        headers: { apikey: supabaseAnonKey, "Content-Type": "application/json" },
        body: JSON.stringify({ email }),
      },
    );
  } catch {
    throw new SignInError("Could not reach the sign-in service. Please try again.");
  }
  if (response.status === 429)
    throw new SignInError("Too many requests. Please wait a few minutes and try again.");
  if (!response.ok) throw new SignInError("The reset link could not be sent. Please try again.");
}

/** The owner of an invitation or reset link chooses a password (with the link's own token), then is signed in. */
export async function acceptInvite(
  accessToken: string,
  refreshToken: string | null,
  password: string,
): Promise<Session> {
  if (!supabaseUrl || !supabaseAnonKey) throw new SignInError("Sign-in is not configured.");
  let response: Response;
  try {
    response = await fetch(`${supabaseUrl}/auth/v1/user`, {
      method: "PUT",
      headers: {
        apikey: supabaseAnonKey,
        Authorization: `Bearer ${accessToken}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ password }),
    });
  } catch {
    throw new SignInError("Could not reach the sign-in service. Please try again.");
  }
  if (!response.ok) {
    const { error_code } = (await response.json().catch(() => ({}))) as { error_code?: string };
    if (error_code === "insufficient_aal") throw new CodeNeededError("Your code is needed first.");
    throw new SignInError("The password was not accepted, or the link has expired.");
  }
  return fromTokens(accessToken, refreshToken);
}

/** True when the account has an authenticator, so its code comes next. */
export async function signInWithPassword(email: string, password: string): Promise<boolean> {
  const [access, refresh, factors] = await supabaseToken("password", { email, password });
  fromTokens(access, refresh);
  return working(factors) !== undefined;
}

/** Development only: the loopback issuer hands out a token for the seeded demo user. */
export async function signInDev(): Promise<Session> {
  let response: Response;
  try {
    response = await fetch(`${devAuthUrl}/token`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
  } catch {
    throw new SignInError("The local dev stack is not running (backend/tools/dev_stack.py).");
  }
  if (!response.ok) throw new SignInError("The local dev issuer refused the request.");
  const data = (await response.json()) as { access_token?: string };
  if (!data.access_token) throw new SignInError("The local dev issuer returned no token.");
  return fromTokens(data.access_token, null);
}

/** A token that is valid for at least a minute, refreshed when it can be; null means signed out.
 * Without an answer the session stays: its token is used until it expires, then this throws and a later call tries again. */
export async function validAccessToken(
  now: () => number = () => Date.now() / 1000,
): Promise<string | null> {
  const session = readSession();
  if (!session) return null;
  if (session.expiresAt - now() > REFRESH_MARGIN_SECONDS) return session.accessToken;
  if (authMode === "supabase" && session.refreshToken) {
    // A late answer must not touch a session that was signed out or replaced while we waited.
    const current = () => readSession()?.refreshToken === session.refreshToken;
    try {
      const [access, refresh] = await supabaseToken("refresh_token", {
        refresh_token: session.refreshToken,
      });
      if (current()) return fromTokens(access, refresh).accessToken;
    } catch (e) {
      if (current()) {
        if (!(e instanceof NoAnswerError)) clearSession();
        else if (session.expiresAt <= now()) throw e;
      }
    }
    return readSession()?.accessToken ?? null;
  }
  if (authMode === "dev") return (await signInDev().catch(() => null))?.accessToken ?? null;
  clearSession();
  return null;
}

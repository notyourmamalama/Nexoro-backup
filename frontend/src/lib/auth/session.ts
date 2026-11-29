/**
 * The browser session: a bearer token for the Nexoro API.
 *
 * The token lives in sessionStorage (gone when the tab closes) and is only ever sent to the API.
 * `supabase` mode signs in with email and password against the project's public auth endpoint and
 * refreshes the token shortly before it expires; `dev` mode asks the local development issuer.
 */

import { authMode, devAuthUrl, supabaseAnonKey, supabaseUrl } from "@/lib/config";

export type Session = { accessToken: string; refreshToken: string | null; expiresAt: number };

const KEY = "nexoro.session";
const REFRESH_MARGIN_SECONDS = 60;

export class SignInError extends Error {}

export function jwtExpiry(token: string): number {
  try {
    const payload = token.split(".")[1] ?? "";
    const json = atob(payload.replace(/-/g, "+").replace(/_/g, "/"));
    const exp = (JSON.parse(json) as { exp?: unknown }).exp;
    if (typeof exp === "number") return exp;
  } catch {
    // fall through: an unreadable token is treated as expiring now
  }
  return 0;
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

function fromTokens(accessToken: string, refreshToken: string | null): Session {
  return store({ accessToken, refreshToken, expiresAt: jwtExpiry(accessToken) });
}

async function supabaseToken(grant: "password" | "refresh_token", body: object): Promise<Session> {
  if (!supabaseUrl || !supabaseAnonKey) {
    throw new SignInError("Sign-in is not configured (NEXT_PUBLIC_SUPABASE_URL / _ANON_KEY).");
  }
  const response = await fetch(`${supabaseUrl}/auth/v1/token?grant_type=${grant}`, {
    method: "POST",
    headers: { apikey: supabaseAnonKey, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new SignInError("Email or password is not correct.");
  const data = (await response.json()) as { access_token?: string; refresh_token?: string };
  if (!data.access_token) throw new SignInError("Sign-in did not return a session.");
  return fromTokens(data.access_token, data.refresh_token ?? null);
}

export function signInWithPassword(email: string, password: string): Promise<Session> {
  return supabaseToken("password", { email, password });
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

/** A token that is valid for at least a minute, refreshed when it can be; null means signed out. */
export async function validAccessToken(
  now: () => number = () => Date.now() / 1000,
): Promise<string | null> {
  const session = readSession();
  if (!session) return null;
  if (session.expiresAt - now() > REFRESH_MARGIN_SECONDS) return session.accessToken;
  if (authMode === "supabase" && session.refreshToken) {
    try {
      return (await supabaseToken("refresh_token", { refresh_token: session.refreshToken }))
        .accessToken;
    } catch {
      clearSession();
      return null;
    }
  }
  if (authMode === "dev") return (await signInDev().catch(() => null))?.accessToken ?? null;
  clearSession();
  return null;
}

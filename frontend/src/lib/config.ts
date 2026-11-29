/**
 * Public runtime configuration for the frontend.
 *
 * Only `NEXT_PUBLIC_` variables are available in the browser, and they are inlined at
 * build time. Never read secrets here.
 */

export const DEFAULT_API_URL = "http://localhost:8000";

/** Validate and normalise the API base URL (http/https only, no trailing slash). */
export function resolveApiBaseUrl(value: string | undefined): string {
  const raw = value?.trim() || DEFAULT_API_URL;

  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new Error(`Invalid NEXT_PUBLIC_API_URL: "${raw}"`);
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error(`NEXT_PUBLIC_API_URL must use http or https, got "${url.protocol}"`);
  }

  return `${url.origin}${url.pathname.replace(/\/+$/, "")}`;
}

// The literal `process.env.NEXT_PUBLIC_API_URL` reference is required for build-time inlining.
export const apiBaseUrl = resolveApiBaseUrl(process.env.NEXT_PUBLIC_API_URL);

/**
 * How the browser signs in. `supabase` (the default) uses the project's public password endpoint;
 * `dev` talks to the loopback token issuer of `backend/tools/dev_stack.py` and exists only for local
 * development against a throwaway database.
 */
export type AuthMode = "supabase" | "dev";

export function resolveAuthMode(value: string | undefined): AuthMode {
  return value?.trim() === "dev" ? "dev" : "supabase";
}

export const authMode = resolveAuthMode(process.env.NEXT_PUBLIC_AUTH_MODE);
export const devAuthUrl = (
  process.env.NEXT_PUBLIC_DEV_AUTH_URL?.trim() || "http://localhost:8001"
).replace(/\/+$/, "");
export const supabaseUrl = (process.env.NEXT_PUBLIC_SUPABASE_URL?.trim() ?? "").replace(/\/+$/, "");
export const supabaseAnonKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY?.trim() ?? "";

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

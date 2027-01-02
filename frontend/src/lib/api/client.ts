/** Authenticated calls to the Nexoro API. A 401 means the session is over. */

import { clearSession, goToSecondStep, goToSignIn, validAccessToken } from "../auth/session"; // relative: the unit tests resolve no aliases
import { apiBaseUrl } from "../config";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly code: string | null = null,
  ) {
    super(message);
  }
}

export class SignedOutError extends Error {}
/** Signed in, but the API wants the second step first. The page is already on its way there. */
export class SecondStepError extends SignedOutError {}

/** The session is over: forget it and load the sign-in page afresh. Done here so no caller can miss it by showing
 * the error as its own message; a full load also drops the pages Next keeps in memory. */
function ended(): SignedOutError {
  clearSession();
  goToSignIn();
  return new SignedOutError();
}

const UNREACHABLE = "Nexoro cannot be reached. Check your internet connection.";
const MESSAGES: Record<number, string> = {
  403: "You do not have access to this.",
  404: "That could not be found.",
  409: "That conflicts with the current state.",
  413: "That file is too large.",
  415: "That kind of file is not supported (PDF or plain text only).",
  429: "Too many requests; please wait a moment.",
  502: "An external service refused or could not complete that request. Check the details and try again.",
  503: "The service is temporarily unavailable.",
};

type Init = {
  method?: string;
  /** JSON-encoded unless it is a Blob/File, which is sent as the raw request body (an upload). */
  body?: unknown;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
};

async function send(path: string, init: Init, accept: string): Promise<Response> {
  const token = await validAccessToken();
  if (!token) throw ended();
  const doFetch = init.fetchImpl ?? globalThis.fetch.bind(globalThis);
  const blob = init.body instanceof Blob ? init.body : null;
  const request: RequestInit = {
    method: init.method ?? "GET",
    headers: {
      Accept: accept,
      Authorization: `Bearer ${token}`,
      ...(init.body === undefined
        ? {}
        : { "Content-Type": blob ? blob.type || "application/octet-stream" : "application/json" }),
    },
    body: init.body === undefined ? undefined : (blob ?? JSON.stringify(init.body)),
    cache: "no-store",
    signal: init.signal,
  };
  const response = await doFetch(`${apiBaseUrl}${path}`, request).catch((e: unknown) => {
    throw init.signal?.aborted ? e : new Error(UNREACHABLE); // the browser's own words say nothing to a person
  });
  if (response.status === 401) throw ended();
  if (!response.ok) {
    let code: string | null = null;
    try {
      const detail = ((await response.json()) as { detail?: unknown }).detail;
      if (typeof detail === "string") code = detail;
    } catch {
      // no JSON body: the status text is enough
    }
    if (response.status === 403 && code === "mfa_required") {
      goToSecondStep();
      throw new SecondStepError();
    }
    throw new ApiError(
      response.status,
      MESSAGES[response.status] ??
        (response.status >= 500
          ? "Something went wrong on our side. Please try again in a moment."
          : `That was not accepted (${response.status}). Check it and try again.`),
      code,
    );
  }
  return response;
}

export async function apiFetch<T>(path: string, init: Init = {}): Promise<T> {
  return (await (await send(path, init, "application/json")).json()) as T;
}

/** The raw bytes of a response (a file download), still authenticated. */
export async function apiBlob(path: string, init: Init = {}): Promise<Blob> {
  return (await send(path, init, "*/*")).blob();
}

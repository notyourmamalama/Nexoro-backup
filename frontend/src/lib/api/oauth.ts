/** The way back from a provider's sign-in screen. The backend checks the state (this user, this workspace,
 *  once, in time); nothing here is trusted beyond choosing which message to show. */

/** Which workspace started the sign-in, kept in this tab only. */
export const PENDING_TENANT = "nexoro.oauth.tenant";

export type Callback =
  { kind: "complete"; state: string; code: string } | { kind: "denied" } | { kind: "invalid" };

export function readCallback(search: string): Callback {
  const query = new URLSearchParams(search);
  if (query.get("error")) return { kind: "denied" }; // the provider's own text is never shown
  const state = query.get("state");
  const code = query.get("code");
  return state && code ? { kind: "complete", state, code } : { kind: "invalid" };
}

/** Why a reconnect was refused. The connection is left exactly as it was in all three. */
const ACCOUNT_TEXT: Record<string, string> = {
  account_mismatch:
    "That is a different account from the one connected here, so nothing was changed. Choose Reconnect again and sign in with the original account. To use the other account, add it as a new connection.",
  account_unavailable:
    "We could not check which account you signed in with, so nothing was changed. Please try Reconnect again.",
  account_unknown:
    "We cannot tell which account this connection was made with, so it cannot be reconnected. Disconnect it, connect again, then give your agents access again.",
};

export function failureText(
  status: number | null,
  fallback: string,
  code: string | null = null,
): string {
  if (status === 409 && code && Object.hasOwn(ACCOUNT_TEXT, code)) return ACCOUNT_TEXT[code];
  if (status === 409)
    return "That sign-in expired or was already used. Start again from Integrations.";
  if (status === 422)
    return "Not every permission needed was given, so nothing was connected. Start again from Integrations.";
  return fallback;
}

/** Connected accounts: what a customer sees and can press. No fetching here, so each state can be rendered in a
 * test. A key typed here is read from the form on submit and cleared at once; it is never kept in React state. */

import type { FormEvent } from "react";

import type { Connection, Connector } from "../lib/api/agents";
import type { Membership } from "../lib/api/nexoro";
import type { Part } from "./dashboard-view";

export type IntegrationConnector = Connector & {
  auth_type: "oauth2" | "api_key";
  scopes: Record<string, string>;
};
export type IntegrationConnection = Connection & {
  auth_type: "oauth2" | "api_key";
  owner_id: string;
  expires_at: string | null;
  updated_at: string;
  /** the provider refused to renew the current sign-in; null when the server could not tell */
  needs_reauthorisation?: boolean | null;
};
export type Revocation = "confirmed" | "unconfirmed" | "shared";
export type Integrations = {
  connectors: IntegrationConnector[];
  connections: IntegrationConnection[];
  /** per connector: whether the provider confirmed the latest disconnection */
  revocations: Record<string, Revocation>;
  /** per OAuth connection: its latest token refresh was refused, or we could not tell */
  access?: Record<string, "refused" | "unchecked" | undefined>;
};
/** The parts of a recorded tool call that say whether the stored sign-in still works. */
export type AccessAttempt = { status: string; error_code: string | null; created_at: string };

/** The server's record of a refused renewal wins; if it could not be read, never call it working. */
export function recordedAccess(
  needs: boolean | null | undefined,
  fromCalls: "refused" | "unchecked" | undefined,
): "refused" | "unchecked" | undefined {
  if (needs === true) return "refused";
  return needs === null ? (fromCalls ?? "unchecked") : fromCalls;
}

/** True when the newest call that got as far as the sign-in was refused a refresh, and nothing has replaced the
 * sign-in since. Derived on each read: the connection record is never changed by this.
 * shortcut: sees only agent tool calls, within the rows given; ``needs_reauthorisation`` covers the other paths. */
export function refreshRefused(newestFirst: AccessAttempt[], updatedAt: string): boolean {
  const last = newestFirst.find(
    (a) => a.status === "succeeded" || a.error_code === "refresh_refused",
  );
  return (
    last?.error_code === "refresh_refused" && Date.parse(last.created_at) > Date.parse(updatedAt)
  );
}
export type Viewer = { userId: string; role: Membership["role"] | null };
export type Failure = { target: string; message: string };

/** Need something this form does not collect (a second secret) or are not offered to customers yet. */
const NOT_SELF_SERVE = ["slack", "agentidentity_phone", "browser"];

/** Only "connected" is usable. A revoked connection is gone for good, so it reads as disconnected. */
export function connectionState(
  c: Pick<IntegrationConnection, "status" | "expires_at">,
  now: number = Date.now(),
): "connected" | "needs_reconnect" | "disconnected" {
  if (c.status === "revoked") return "disconnected";
  if (c.status === "expired") return "needs_reconnect";
  return c.expires_at && Date.parse(c.expires_at) <= now ? "needs_reconnect" : "connected";
}

/** The most recently disconnected account of each connector. */
export function lastRevoked(connections: IntegrationConnection[]): IntegrationConnection[] {
  const latest = new Map<string, IntegrationConnection>();
  for (const c of connections) {
    const seen = latest.get(c.connector_id);
    if (c.status === "revoked" && (!seen || c.updated_at > seen.updated_at))
      latest.set(c.connector_id, c);
  }
  return [...latest.values()];
}

function revocationText(connector: IntegrationConnector, outcome: Revocation): string {
  const { name } = connector;
  if (outcome === "confirmed")
    return `Last disconnection: ${name} confirmed that access was revoked.`;
  if (outcome === "shared")
    return `Last disconnection: removed from Nexoro. Access was left in place at ${name}, because another connection here may use the same account. To end it there, remove Nexoro's access in your ${name} account, which also stops that other connection.`;
  return connector.auth_type === "api_key"
    ? `Last disconnection: removed from Nexoro. The key itself was not revoked; delete it in your ${name} account.`
    : `Last disconnection: removed from Nexoro, but ${name} did not confirm revocation. Remove Nexoro's access in your ${name} account.`;
}

const button = "rounded-md border border-neutral-400 px-3 py-1 text-sm disabled:opacity-50";
const quiet = "text-xs text-neutral-500";

function KeyForm({
  id,
  name,
  action,
  busy,
  onKey,
}: {
  id: string;
  name: string;
  action: "Connect" | "Reconnect";
  busy: boolean;
  onKey: (key: string) => void;
}) {
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const key = String(new FormData(form).get("key") ?? "").trim();
    form.reset();
    if (key) onKey(key);
  }
  return (
    <form onSubmit={submit} className="flex flex-col gap-2">
      <label className={quiet} htmlFor={id}>
        API key from your {name} account (stored encrypted; never shown again)
      </label>
      <input
        id={id}
        name="key"
        type="password"
        autoComplete="off"
        required
        className="rounded-md border border-neutral-300 bg-transparent px-2 py-1 dark:border-neutral-700"
      />
      <button type="submit" disabled={busy} className={`${button} self-start`}>
        {action}
      </button>
    </form>
  );
}

export function IntegrationsView({
  data,
  viewer,
  busy,
  failure,
  onConnect,
  onReconnect,
  onDisconnect,
  onAuthorize,
}: {
  data: Part<Integrations>;
  viewer: Viewer;
  busy: boolean;
  failure: Failure | null;
  onConnect: (connector: IntegrationConnector, key: string) => void;
  onReconnect: (connection: IntegrationConnection, key: string) => void;
  onDisconnect: (connection: IntegrationConnection) => void;
  /** go to the provider's sign-in screen; with a connection, to reauthorise it */
  onAuthorize: (connector: IntegrationConnector, connection?: IntegrationConnection) => void;
}) {
  if (data.state === "loading") return <p className="text-sm text-neutral-500">Loading…</p>;
  if (data.state === "error")
    return (
      <p role="alert" className="text-sm text-red-700 dark:text-red-400">
        {data.message}
      </p>
    );
  const { connectors, connections, revocations, access = {} } = data.data;
  if (connectors.length === 0)
    return <p className="text-sm text-neutral-500">No integrations are available yet.</p>;
  const owner = viewer.role === "owner";
  const alert = (target: string) =>
    failure?.target === target ? (
      <p role="alert" className="text-xs text-red-700 dark:text-red-400">
        {failure.message}
      </p>
    ) : null;

  return (
    <ul className="flex flex-col gap-6">
      {connectors.map((connector) => {
        const mine = connections.filter(
          (c) => c.connector_id === connector.id && connectionState(c) !== "disconnected",
        );
        const byKey = connector.auth_type === "api_key" && !NOT_SELF_SERVE.includes(connector.id);
        return (
          <li
            key={connector.id}
            data-testid={`integration-${connector.id}`}
            className="flex flex-col gap-2 text-sm"
          >
            <h2 className="font-medium">{connector.name}</h2>
            <p className={quiet}>{connector.description}</p>
            {mine.length === 0 ? (
              <>
                <p data-testid="state">Disconnected</p>
                {!byKey && connector.auth_type === "api_key" ? (
                  <p className={quiet}>Connecting this from the app is not available yet.</p>
                ) : !connector.configured ? (
                  <p className={quiet}>This service is not set up on this installation.</p>
                ) : !byKey ? (
                  viewer.role === "owner" || viewer.role === "member" ? (
                    <>
                      <ul className={`${quiet} list-disc pl-4`}>
                        {Object.values(connector.scopes).map((text) => (
                          <li key={text}>{text}</li>
                        ))}
                      </ul>
                      <button
                        type="button"
                        disabled={busy}
                        className={`${button} self-start`}
                        onClick={() => onAuthorize(connector)}
                      >
                        Connect
                      </button>
                    </>
                  ) : (
                    <p className={quiet}>Only owners and members can connect this.</p>
                  )
                ) : !owner ? (
                  <p className={quiet}>Only a workspace owner can connect this.</p>
                ) : (
                  <KeyForm
                    id={`key-${connector.id}`}
                    name={connector.name}
                    action="Connect"
                    busy={busy}
                    onKey={(key) => onConnect(connector, key)}
                  />
                )}
                {alert(connector.id)}
              </>
            ) : (
              mine.map((c) => {
                const expired = connectionState(c) === "needs_reconnect";
                const refused = !expired && access[c.id] === "refused";
                const mayAuthorize =
                  connector.auth_type === "oauth2" && (owner || c.owner_id === viewer.userId);
                return (
                  <div key={c.id} className="flex flex-col gap-2">
                    <p data-testid="state">
                      {expired
                        ? "Needs reconnecting — it cannot be used now"
                        : refused
                          ? "Reauthorisation required — renewing access was refused"
                          : access[c.id] === "unchecked"
                            ? "Connection recorded — could not check that it still works"
                            : "Connected"}
                      <span className={quiet}> · {c.label}</span>
                    </p>
                    {expired || refused ? (
                      mayAuthorize ? (
                        <button
                          type="button"
                          disabled={busy}
                          className={`${button} self-start`}
                          onClick={() => onAuthorize(connector, c)}
                        >
                          Reconnect
                        </button>
                      ) : owner && byKey && c.status === "expired" ? (
                        <KeyForm
                          id={`key-${c.id}`}
                          name={connector.name}
                          action="Reconnect"
                          busy={busy}
                          onKey={(key) => onReconnect(c, key)}
                        />
                      ) : (
                        <p className={quiet}>
                          {byKey
                            ? "Only a workspace owner can reconnect this."
                            : "Only the person who connected this, or an owner, can reconnect it."}
                        </p>
                      )
                    ) : null}
                    {owner || c.owner_id === viewer.userId ? (
                      <details>
                        <summary className="cursor-pointer">Disconnect</summary>
                        <p className={`${quiet} py-1`}>
                          Your agents lose access and the stored credential is deleted. This cannot
                          be undone.
                        </p>
                        <button
                          type="button"
                          disabled={busy}
                          className={button}
                          onClick={() => onDisconnect(c)}
                        >
                          Yes, disconnect {connector.name}
                        </button>
                      </details>
                    ) : null}
                    {alert(c.id)}
                  </div>
                );
              })
            )}
            {revocations[connector.id] ? (
              <p className={quiet} data-testid="revocation">
                {revocationText(connector, revocations[connector.id])}
              </p>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

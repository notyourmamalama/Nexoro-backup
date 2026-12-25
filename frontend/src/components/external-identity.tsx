"use client";

import { useEffect, useState, type FormEvent } from "react";

import {
  IDENTITY_CONNECTOR,
  canProvisionIdentity,
  STATE_TEXT,
  syncSummary,
  identityState,
  suggestHandle,
  providerActivity,
  type AgentIdentity,
  type Connection,
  type InboundEvent,
} from "@/lib/api/agents";
import {
  connectIdentity,
  getIdentity,
  listConnections,
  listInbound,
  provisionMailbox,
  syncMailbox,
} from "@/lib/api/agents-api";
import { ApiError } from "@/lib/api/client";
import type { Agent } from "@/lib/api/nexoro";

const field =
  "rounded-md border border-neutral-300 bg-transparent px-2 py-1 dark:border-neutral-700";
const button = "rounded-md border border-neutral-400 px-3 py-1 text-sm disabled:opacity-50";

/** The agent's external identity at Agent Identity, as the platform records it. Nothing here is a mock:
 *  every line comes from the backend, and the buttons call the same owner-checked routes. */
export function ExternalIdentity({
  tenantId,
  agent,
  isOwner,
  canRead,
}: {
  tenantId: string;
  agent: Agent;
  isOwner: boolean;
  canRead: boolean;
}) {
  const [identity, setIdentity] = useState<AgentIdentity | null>(null);
  const [connection, setConnection] = useState<Connection | undefined>();
  const [events, setEvents] = useState<InboundEvent[]>([]);
  const [denied, setDenied] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [key, setKey] = useState("");

  const mailbox = identity?.channels.find((c) => !c.shared);

  const [rev, setRev] = useState(0); // bumped after every change so the page re-reads the backend

  useEffect(() => {
    if (!canRead) return;
    let live = true;
    (async () => {
      try {
        const [who, connections] = await Promise.all([
          getIdentity(tenantId, agent.id),
          listConnections(tenantId),
        ]);
        const mine = connections.filter((c) => c.connector_id === IDENTITY_CONNECTOR);
        const box = who.channels.find((c) => !c.shared);
        const inbound = box ? await listInbound(tenantId, box.channel_id).catch(() => []) : [];
        if (!live) return;
        setIdentity(who);
        setConnection(mine.find((c) => c.status === "active") ?? mine[0]);
        setEvents(inbound);
        setDenied(false);
      } catch {
        if (live) setDenied(true); // viewers, or the service being down: nothing is guessed
      }
    })();
    return () => {
      live = false;
    };
  }, [tenantId, agent.id, canRead, rev]);

  // `work` may return its own message, which replaces `done` (the pull's result must not be erased).
  async function act(work: () => Promise<unknown>, done: string, fail: string) {
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      const message = await work();
      setNote(typeof message === "string" && message ? message : done);
      setRev((n) => n + 1);
    } catch (e) {
      setError(e instanceof Error && e.message ? e.message : fail);
    } finally {
      setBusy(false);
    }
  }

  function connect(event: FormEvent) {
    event.preventDefault();
    if (!key.trim()) return setError("Paste the organisation API key from Agent Identity.");
    void act(
      async () => {
        await connectIdentity(tenantId, "Agent Identity", key.trim());
        setKey("");
      },
      "Connected. The key is stored encrypted and is not shown again.",
      "Could not connect. Agent Identity must accept the key and it must be an organisation key.",
    );
  }

  function provision(event: FormEvent) {
    event.preventDefault();
    if (!connection || !canProvisionIdentity(agent.name)) return;
    void act(
      () =>
        provisionMailbox(tenantId, {
          connection_id: connection.id,
          agent_id: agent.id,
          username: suggestHandle(agent.name),
          display_name: agent.name,
        }).catch((e: unknown) => {
          throw e instanceof ApiError && e.status === 409
            ? new Error(
                "That mailbox name is already taken at the provider, or this agent cannot get a mailbox now. Nothing was linked.",
              )
            : e;
        }),
      "Mailbox created and linked to this agent.",
      "Could not create the mailbox. Nothing was linked.",
    );
  }

  if (denied || !canRead) {
    return (
      <p className="text-sm text-neutral-500">
        Only owners and members can see an agent&apos;s external identity.
      </p>
    );
  }
  if (!identity) return <p className="text-sm text-neutral-500">Loading…</p>;

  const state = identityState(connection, mailbox);
  const activity = providerActivity(identity.recent_executions);
  return (
    <div className="flex flex-col gap-3 text-sm" data-testid="external-identity" data-state={state}>
      <p>
        <span className="font-medium">Provider:</span> Agent Identity (agent-identity.dev){" "}
        <span className="text-xs text-neutral-500">· this agent keeps its Nexoro identity</span>
      </p>
      <p data-testid="identity-state">{STATE_TEXT[state]}</p>

      {mailbox ? (
        <div className="flex flex-col gap-1">
          <p>
            <span className="font-medium">Email address:</span>{" "}
            <span data-testid="mailbox-address">{mailbox.address}</span>
          </p>
          <ul className="ml-4 list-disc text-xs text-neutral-600 dark:text-neutral-400">
            <li>Read its mailbox: available inside a task that carries the tool.</li>
            <li>Prepare drafts: available inside a task that carries the tool.</li>
            <li>
              Send: {mailbox.can_send ? "permitted, but" : "not permitted for this agent; and"}{" "}
              every send needs an owner&apos;s approval of the exact message.
            </li>
            <li>Phone, secrets vault and agent-to-agent: not enabled.</li>
          </ul>
          <p className="text-xs text-neutral-500">
            Requests typed in the chat carry no tools, so the agent does not use this mailbox from
            chat.
          </p>
        </div>
      ) : null}

      {isOwner && state === "not_connected" ? (
        <form onSubmit={connect} className="flex flex-col gap-2">
          <label className="text-xs text-neutral-600 dark:text-neutral-400" htmlFor="aid-key">
            Organisation API key from your Agent Identity account (stored encrypted on the server;
            never shown to agents or in this page again)
          </label>
          <input
            id="aid-key"
            type="password"
            autoComplete="off"
            value={key}
            onChange={(e) => setKey(e.target.value)}
            className={field}
          />
          <button type="submit" disabled={busy} className={`${button} self-start`}>
            Connect Agent Identity
          </button>
        </form>
      ) : null}

      {isOwner && state === "not_provisioned" && canProvisionIdentity(agent.name) ? (
        <form onSubmit={provision} className="flex flex-col gap-2">
          <p className="text-xs text-neutral-600 dark:text-neutral-400">
            Creates one real identity at the provider for {agent.name}, with the mailbox name{" "}
            <span className="font-mono" data-testid="fixed-handle">
              {suggestHandle(agent.name)}
            </span>{" "}
            (the name stays reserved at the provider for good, even if the identity is suspended).
            Sending stays off. Pressing it again reuses the same mailbox.
          </p>
          <button type="submit" disabled={busy} className={`${button} self-start`}>
            Create mailbox for {agent.name}
          </button>
        </form>
      ) : null}

      {isOwner && state === "not_provisioned" && !canProvisionIdentity(agent.name) ? (
        <p className="text-xs text-neutral-500">
          This agent&apos;s name cannot be turned into a mailbox name.
        </p>
      ) : null}

      {!isOwner && (state === "not_connected" || state === "not_provisioned") ? (
        <p className="text-xs text-neutral-500">Only an owner can connect or create a mailbox.</p>
      ) : null}

      {mailbox && state === "active" ? (
        <div className="flex flex-col gap-2">
          <button
            type="button"
            disabled={busy}
            className={`${button} self-start`}
            onClick={() =>
              void act(
                async () => syncSummary(await syncMailbox(tenantId, mailbox.channel_id)),
                "",
                "Could not check the mailbox right now.",
              )
            }
          >
            Check mailbox now
          </button>
          <div>
            <p className="font-medium">Recent inbound mail</p>
            {events.length === 0 ? (
              <p className="text-xs text-neutral-500">None stored yet.</p>
            ) : (
              <ul className="text-xs" data-testid="inbound-events">
                {events.map((e) => (
                  <li key={e.id}>
                    {e.sender} · {e.subject || "(no subject)"} · {e.status}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      ) : null}

      <div>
        <p className="font-medium">Recent provider activity</p>
        {activity.length === 0 ? (
          <p className="text-xs text-neutral-500">No tool calls yet.</p>
        ) : (
          <ul className="text-xs" data-testid="provider-activity">
            {activity.map((e) => (
              <li key={e.id}>
                {e.tool_id.replace("agentidentity.", "")} · {e.status}
                {e.error_code ? ` (${e.error_code})` : ""} ·{" "}
                {new Date(e.created_at).toLocaleString()}
              </li>
            ))}
          </ul>
        )}
      </div>

      {note ? <p className="text-xs text-emerald-700 dark:text-emerald-400">{note}</p> : null}
      {error ? (
        <p role="alert" className="text-xs text-red-700 dark:text-red-400">
          {error}
        </p>
      ) : null}
    </div>
  );
}

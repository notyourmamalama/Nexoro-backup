"use client";

import { useState } from "react";

import {
  connectClient,
  newConnection,
  newMailbox,
  provisionMailbox,
  type MonitoredAgent,
} from "../lib/api/studio";
import { AgentSelect } from "./studio-skills";
import { ActionForm, DataTable, Field, must, Panel, Pill } from "./studio-ui";

type Connector = { id: string; name: string; use: string; by: string };
/** The connectors the backend registers (`build_connector_catalog`), and who can connect each one. */
const CONNECTORS: Connector[] = [
  { id: "gmail", name: "Gmail", use: "Email", by: "The client, by signing in with Google" },
  { id: "slack", name: "Slack", use: "Messages", by: "Staff, with a bot token and signing secret" },
  {
    id: "agentmail",
    name: "AgentMail",
    use: "Agent mailboxes",
    by: "Staff or the client, with an API key",
  },
  {
    id: "agentidentity",
    name: "Agent Identity",
    use: "Agent mailbox",
    by: "Staff or the client, with an API key",
  },
  {
    id: "agentidentity_phone",
    name: "Agent Identity phone",
    use: "Inbound phone",
    by: "Staff, with an API key",
  },
  {
    id: "browser",
    name: "Browser",
    use: "Web pages",
    by: "Staff, only where the backend runs a browser sandbox",
  },
];
const WITH_KEY = CONNECTORS.filter((c) => c.id !== "gmail");

export function ConnectorCatalog() {
  return (
    <Panel
      title="Supported integrations"
      flush
      note="Whether a client has connected one is not something the server tells staff."
    >
      <DataTable
        caption="Supported integrations"
        rows={[
          ...CONNECTORS,
          {
            id: "google-workspace",
            name: "Google Workspace",
            use: "Calendar, Drive and Docs",
            by: "",
          },
        ]}
        rowKey={(c) => c.id}
        empty=""
        columns={[
          { label: "Integration", cell: (c) => <span className="font-medium">{c.name}</span> },
          { label: "Used for", cell: (c) => c.use },
          {
            label: "Who connects it",
            cell: (c) => c.by || <span className="st-muted">Only Gmail is supported</span>,
          },
          {
            label: "Support",
            cell: (c) =>
              c.by ? <Pill tone="ok">Supported</Pill> : <Pill tone="none">Not implemented</Pill>,
          },
        ]}
      />
    </Panel>
  );
}

/** Staff connect a client's provider account with its API key, then create mailboxes on that connection. The key is
 * sent once, sealed by the server for that client and never shown again; the form is cleared after sending. */
export function StudioIntegrations({
  tenant,
  agents,
}: {
  tenant: string;
  agents: MonitoredAgent[];
}) {
  const [connector, setConnector] = useState("agentmail");
  return (
    <>
      <Panel
        title="Connect an account"
        note="The key is checked with the provider, sealed for this client and never shown again."
      >
        <ActionForm
          buttons={[{ label: "Connect", kind: "primary" }]}
          prepare={({ text }) => {
            const request = must(
              newConnection(tenant, connector, text("label"), text("key"), text("secret")),
            );
            if (connector === "slack" && !request.body.signing_secret)
              throw new Error("Slack needs the app's signing secret.");
            return {
              tenant,
              run: async () =>
                `Connected ${connector}. The connection id is ${(await connectClient(request)).connection_id}. Note it: Studio cannot list it later.`,
            };
          }}
        >
          <Field label="Integration">
            <select
              className="st-input"
              value={connector}
              onChange={(e) => setConnector(e.target.value)}
            >
              {WITH_KEY.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Label">
            <input name="label" required maxLength={100} className="st-input" />
          </Field>
          <Field label={connector === "slack" ? "Bot token" : "API key"}>
            <input
              name="key"
              type="password"
              required
              autoComplete="off"
              maxLength={500}
              className="st-input"
            />
          </Field>
          {connector === "slack" ? (
            <Field label="Signing secret">
              <input
                name="secret"
                type="password"
                required
                autoComplete="off"
                maxLength={200}
                className="st-input"
              />
            </Field>
          ) : null}
        </ActionForm>
      </Panel>
      <Panel title="Create a mailbox" note="Works on an AgentMail connection.">
        <ActionForm
          buttons={[{ label: "Create mailbox", kind: "primary" }]}
          prepare={({ text, on }) => {
            const request = must(
              newMailbox(
                tenant,
                text("connection"),
                text("username"),
                text("display"),
                text("agent"),
                on("send"),
              ),
            );
            return {
              tenant,
              run: async () => {
                const made = await provisionMailbox(request);
                return `Created the mailbox ${made.address}. Its id is ${made.channel_id}. Note it: Studio cannot list it later.`;
              },
            };
          }}
        >
          <Field label="Connection id">
            <input name="connection" required spellCheck={false} className="st-input st-id" />
          </Field>
          <Field label="Mailbox name">
            <input name="username" required maxLength={64} className="st-input" />
          </Field>
          <Field label="Display name">
            <input name="display" required maxLength={100} className="st-input" />
          </Field>
          <AgentSelect agents={agents} optional="Shared by the workspace" />
          <label className="st-check st-wide">
            <input name="send" type="checkbox" />
            That agent may propose sending from it (a person still approves each message)
          </label>
        </ActionForm>
      </Panel>
    </>
  );
}

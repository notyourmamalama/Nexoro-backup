"use client";

import { accessChange, sendAccess, type MonitoredAgent } from "../lib/api/studio";
import { AgentSelect } from "./studio-skills";
import { ActionForm, Field, must, Panel } from "./studio-ui";

/** Staff choose which of a client's agents may use a mailbox (and whether it may send from it) or a connection. A
 * connection with no grant is refused at the agent's next call. Sending still needs a person's approval of each
 * message, which this form cannot turn off. The server audits each change. */
export function StudioPermissions({
  tenant,
  agents,
}: {
  tenant: string;
  agents: MonitoredAgent[];
}) {
  return (
    <Panel
      title="Agent access to a mailbox or connection"
      note="Without a grant, an agent's calls are refused. A person still approves each message it sends."
    >
      <ActionForm
        buttons={[
          { label: "Save access", value: "save", kind: "primary" },
          { label: "Remove access", value: "remove", kind: "danger" },
        ]}
        prepare={({ text, on, button }) => {
          const remove = button === "remove";
          const request = must(
            accessChange(tenant, text("what"), text("target"), text("agent"), remove, on("send")),
          );
          return {
            tenant,
            confirm: remove
              ? {
                  title: "Remove this access?",
                  impact: ["The agent's next call to it is refused."],
                  action: "Remove access",
                }
              : undefined,
            run: async () => {
              await sendAccess(request);
              return remove
                ? `Removed the agent's ${text("what")} access.`
                : `Saved the agent's ${text("what")} access.`;
            },
          };
        }}
      >
        <Field label="Access to">
          <select name="what" defaultValue="mailbox" className="st-input">
            <option value="mailbox">mailbox</option>
            <option value="connection">connection</option>
          </select>
        </Field>
        <Field label="Mailbox or connection id">
          <input name="target" required spellCheck={false} className="st-input st-id" />
        </Field>
        <AgentSelect agents={agents} />
        <label className="st-check st-wide">
          <input name="send" type="checkbox" />
          Mailbox only: the agent may propose sending from it
        </label>
      </ActionForm>
    </Panel>
  );
}

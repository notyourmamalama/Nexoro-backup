"use client";

import { newVersion, publishVersion } from "../lib/api/studio";
import { ActionForm, Field, must, TierSelect } from "./studio-ui";

/** Staff edit one agent: new instructions and tier are published as its next version (the old ones stay), and its
 * token limit can be set or cleared. New tasks use the new version. The server audits the change. */
export function StudioConfigure({
  tenant,
  agent,
  onDone,
}: {
  tenant: string;
  agent: string;
  onDone?: () => void;
}) {
  return (
    <ActionForm
      buttons={[{ label: "Publish version", kind: "primary" }]}
      onDone={onDone}
      prepare={({ text, on }) => {
        const request = must(
          newVersion(tenant, agent, text("instructions"), text("tier"), text("limit"), on("clear")),
        );
        return {
          tenant,
          confirm: {
            title: "Publish a new version?",
            impact: [
              "The new instructions replace the published ones for every new task.",
              "Earlier versions are kept, but Studio cannot show them or switch back.",
            ],
            action: "Publish version",
          },
          run: async () =>
            `Published version ${(await publishVersion(request)).version} of the agent. New tasks use it.`,
        };
      }}
    >
      <Field
        label="Instructions"
        hint="The present instructions are the client's own words, so the server does not show them to staff. This replaces all of them."
        wide
      >
        <textarea name="instructions" required maxLength={8000} rows={7} className="st-input" />
      </Field>
      <TierSelect />
      <Field label="Token limit" hint="Empty keeps the present limit, which cannot be read here.">
        <input name="limit" inputMode="numeric" className="st-input" />
      </Field>
      <label className="st-check st-wide">
        <input name="clear" type="checkbox" />
        Remove the agent&apos;s token limit
      </label>
    </ActionForm>
  );
}

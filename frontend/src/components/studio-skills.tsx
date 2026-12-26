"use client";

import { assignSkill, removeSkill, skillChange, type MonitoredAgent } from "../lib/api/studio";
import { ActionForm, Field, must, Panel } from "./studio-ui";

/** The agents of a workspace that can still be changed. The server gives staff ids, not names. */
export function AgentSelect({ agents, optional }: { agents: MonitoredAgent[]; optional?: string }) {
  return (
    <Field label={optional ? "Agent (optional)" : "Agent"}>
      <select name="agent" required={!optional} defaultValue="" className="st-input">
        <option value="" disabled={!optional}>
          {optional ?? "Choose an agent"}
        </option>
        {agents
          .filter((a) => a.lifecycle !== "retired")
          .map((a) => (
            <option key={a.id} value={a.id}>
              {a.coordinator ? "Lead" : "Specialist"} {a.id}
            </option>
          ))}
      </select>
    </Field>
  );
}

/** Staff give one of a client's agents a skill version, or take the skill away. The agent may use only the tools its
 * skills grant, so after an assignment the page shows the tools the skill grants. The server audits each change. */
export function StudioSkills({ tenant, agents }: { tenant: string; agents: MonitoredAgent[] }) {
  return (
    <Panel
      title="Assign or remove a skill"
      note="An agent can use only the tools its skills grant. The skill's id comes from the client's workspace."
    >
      <ActionForm
        buttons={[
          { label: "Assign skill", value: "assign", kind: "primary" },
          { label: "Remove skill", value: "remove", kind: "danger" },
        ]}
        prepare={({ text, button }) => {
          const remove = button === "remove";
          const request = must(
            skillChange(tenant, text("agent"), text("skill"), text("version"), remove),
          );
          return {
            tenant,
            confirm: remove
              ? {
                  title: "Remove this skill?",
                  impact: ["The agent loses the tools that only this skill granted."],
                  action: "Remove skill",
                }
              : undefined,
            run: async () => {
              if (remove) {
                await removeSkill(request);
                return "Removed the skill from the agent.";
              }
              const { tools } = await assignSkill(request);
              return tools.length === 0
                ? "Assigned the skill. It grants no tools."
                : `Assigned the skill. It grants: ${tools.join(", ")}.`;
            },
          };
        }}
      >
        <AgentSelect agents={agents} />
        <Field label="Skill id">
          <input name="skill" required spellCheck={false} className="st-input st-id" />
        </Field>
        <Field label="Skill version" hint="Needed to assign, not to remove.">
          <input name="version" inputMode="numeric" className="st-input" />
        </Field>
      </ActionForm>
    </Panel>
  );
}

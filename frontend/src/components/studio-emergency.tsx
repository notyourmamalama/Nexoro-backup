"use client";

import { useState } from "react";

import { sendStop, stopRequest, type StopScope } from "../lib/api/studio";
import { useStudio } from "./studio-store";
import { ActionForm, Field, must, Note, Panel, Pill, type Confirm } from "./studio-ui";

/** What each stop and resume does in the database, so staff read the real consequences before confirming. */
const IMPACT: Record<StopScope, { stop: string[]; resume: string[] }> = {
  all: {
    stop: [
      "No agent of any client can start or continue a task.",
      "Running tasks fail when their time slot ends, and are not retried.",
    ],
    resume: ["Queued tasks of every client can run again.", "Tasks that failed stay failed."],
  },
  tenant: {
    stop: [
      "The client and its agents lose access to the workspace.",
      "Its running tasks fail now and are not retried.",
    ],
    resume: ["The client can use the workspace again.", "Tasks that failed stay failed."],
  },
  agent: {
    stop: [
      "This agent's running tasks fail now and are not retried.",
      "Its queued tasks wait until it is resumed. Other agents carry on.",
    ],
    resume: ["The agent's queued tasks can run again.", "Tasks that failed stay failed."],
  },
};

const NAMES: Record<StopScope, { stop: string; resume: string; word: string; title: string }> = {
  all: {
    stop: "Stop everything",
    resume: "Resume execution",
    word: "STOP ALL",
    title: "all execution",
  },
  tenant: { stop: "Suspend", resume: "Reactivate", word: "SUSPEND", title: "this workspace" },
  agent: { stop: "Stop agent", resume: "Resume agent", word: "STOP", title: "this agent" },
};

/** Stop or resume one thing: a reason, then a confirmation that says what will happen. The server records both. */
export function StopForm({
  scope,
  tenant = "",
  agent = "",
  only,
  onDone,
  children,
}: {
  scope: StopScope;
  tenant?: string;
  agent?: string;
  /** offer one direction only, when the present state is known */
  only?: "stop" | "resume";
  onDone?: () => void;
  children?: React.ReactNode;
}) {
  const { save, refreshPlatform } = useStudio();
  const names = NAMES[scope];
  return (
    <ActionForm
      buttons={[
        ...(only === "resume"
          ? []
          : [{ label: names.stop, value: "stop", kind: "danger" as const }]),
        ...(only === "stop" ? [] : [{ label: names.resume, value: "resume" }]),
      ]}
      onDone={onDone}
      prepare={({ text, button }) => {
        const stop = button === "stop";
        const client = (tenant || text("tenant")).trim().toLowerCase();
        const request = must(
          stopRequest(scope, client, agent || text("agent"), stop, text("reason")),
        );
        const confirm: Confirm = {
          title: `${stop ? names.stop : names.resume}?`,
          impact: IMPACT[scope][stop ? "stop" : "resume"],
          action: stop ? names.stop : names.resume,
          word: stop ? names.word : undefined,
        };
        return {
          confirm,
          tenant: scope === "all" ? undefined : client,
          run: async () => {
            await sendStop(request);
            if (scope === "all") await refreshPlatform();
            if (scope === "tenant")
              save(client, { status: stop ? "suspended" : "active", statusAt: Date.now() });
            return scope === "all"
              ? stop
                ? "Stopped all execution."
                : "Resumed all execution."
              : scope === "tenant"
                ? stop
                  ? "Suspended the workspace."
                  : "Reactivated the workspace."
                : stop
                  ? "Stopped the agent."
                  : "Resumed the agent.";
          },
        };
      }}
    >
      {children}
      <Field label="Reason" hint="Required. It is written to the audit log." wide>
        <input name="reason" required maxLength={500} className="st-input" />
      </Field>
    </ActionForm>
  );
}

/** Emergency controls: stop or resume ALL execution, one client, or one agent. The ids can be typed, so a stop never
 * depends on reading the workspace first. */
export function StudioEmergency() {
  const { platform, saved } = useStudio();
  const [scope, setScope] = useState<StopScope>("all");
  return (
    <>
      <Note tone={platform.stopped ? "bad" : platform.stopped === null ? "warn" : undefined}>
        <Pill tone={platform.stopped ? "bad" : platform.stopped === null ? "none" : "ok"}>
          {platform.stopped === null
            ? "Execution state unknown: the server did not answer."
            : platform.stopped
              ? "All execution is stopped."
              : "Execution is running."}
        </Pill>
      </Note>
      <Panel title="Stop or resume" note="Each action asks for a reason and a confirmation.">
        <div className="mb-4 max-w-xs">
          <Field label="What to stop or resume">
            <select
              value={scope}
              onChange={(e) => setScope(e.target.value as StopScope)}
              className="st-input"
            >
              <option value="all">All execution, every client</option>
              <option value="tenant">One client workspace</option>
              <option value="agent">One agent</option>
            </select>
          </Field>
        </div>
        <StopForm key={scope} scope={scope}>
          {scope !== "all" ? (
            <Field label="Workspace id">
              <input
                name="tenant"
                required
                list="studio-saved"
                spellCheck={false}
                className="st-input st-id"
              />
            </Field>
          ) : null}
          {scope === "agent" ? (
            <Field label="Agent id">
              <input name="agent" required spellCheck={false} className="st-input st-id" />
            </Field>
          ) : null}
        </StopForm>
        <datalist id="studio-saved">
          {saved.map((s) => (
            <option key={s.id} value={s.id} />
          ))}
        </datalist>
      </Panel>
    </>
  );
}

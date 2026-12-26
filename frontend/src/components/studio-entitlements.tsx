"use client";

import {
  enforceGrace,
  enrolWorker,
  newEntitlements,
  newSubscription,
  saveSubscription,
  setEntitlements,
} from "../lib/api/studio";
import { useStudio } from "./studio-store";
import { ActionForm, Field, must, Note, Panel } from "./studio-ui";

export function MailboxChoice() {
  return (
    <Field label="Mailboxes">
      <select name="mailboxes" required defaultValue="" className="st-input">
        <option value="" disabled>
          Choose
        </option>
        <option value="yes">Allowed</option>
        <option value="no">Not allowed</option>
      </select>
    </Field>
  );
}

/** Staff set a client's plan, features and limits. The server cannot be asked for the present values, so nothing is
 * preselected: a form that guessed them could change them by accident. */
export function StudioEntitlements({ tenant }: { tenant: string }) {
  const { save } = useStudio();
  return (
    <>
      <Note>
        The present plan and limits cannot be read here: the server only accepts changes. Each form
        replaces everything it shows.
      </Note>
      <Panel
        title="Features and limits"
        note="Enforced by the server on the client's own requests."
      >
        <ActionForm
          buttons={[{ label: "Save limits", kind: "primary" }]}
          prepare={({ text }) => {
            const request = must(newEntitlements(tenant, text("mailboxes") === "yes", text("max")));
            const max = request.body.max_agents;
            return {
              tenant,
              confirm: {
                title: "Replace this client's limits?",
                impact: [
                  `Mailboxes: ${request.body.mailboxes_enabled ? "allowed" : "not allowed"}.`,
                  `Most active agents: ${max === null ? "no limit" : max.toLocaleString()}.`,
                ],
                action: "Save limits",
              },
              run: async () => {
                await setEntitlements(request);
                return "Saved the client's features and limits.";
              },
            };
          }}
        >
          <MailboxChoice />
          <Field label="Most active agents" hint="Empty means no limit.">
            <input name="max" inputMode="numeric" className="st-input" />
          </Field>
        </ActionForm>
      </Panel>
      <Panel
        title="Plan and subscription"
        note="The plan's limits are copied to the client, over the ones above."
      >
        <ActionForm
          buttons={[{ label: "Save subscription", kind: "primary" }]}
          prepare={({ text }) => {
            const request = must(
              newSubscription(tenant, text("plan"), text("state"), text("grace")),
            );
            const { state, plan, grace_days } = request.body;
            const canceled = state === "canceled";
            return {
              tenant,
              confirm: {
                title: canceled ? "Cancel this subscription?" : "Change this subscription?",
                impact: [
                  `The limits of the plan "${plan}" replace the client's limits.`,
                  canceled
                    ? "The workspace is suspended now and its running tasks fail for good."
                    : state === "past_due"
                      ? `The client keeps access for ${grace_days} days. After that, staff must check the grace period below.`
                      : "If the client was canceled or past due, its workspace is reactivated.",
                ],
                action: canceled ? "Cancel subscription" : "Save subscription",
                word: canceled ? "CANCEL" : undefined,
              },
              run: async () => {
                await saveSubscription(request);
                if (canceled) save(tenant, { status: "suspended", statusAt: Date.now() });
                // it may or may not have been reactivated, and the server does not say which
                else if (state !== "past_due") save(tenant, { status: null, statusAt: null });
                return `Saved the subscription: ${plan}, ${state.replace("_", " ")}.`;
              },
            };
          }}
        >
          <Field label="Plan code" hint="Plans are set under Platform Settings.">
            <input name="plan" required maxLength={50} spellCheck={false} className="st-input" />
          </Field>
          <Field label="State">
            <select name="state" required defaultValue="" className="st-input">
              <option value="" disabled>
                Choose
              </option>
              <option value="trialing">trialing</option>
              <option value="active">active</option>
              <option value="past_due">past due</option>
              <option value="canceled">canceled</option>
            </select>
          </Field>
          <Field label="Grace days" hint="0 to 90. Used when past due.">
            <input name="grace" inputMode="numeric" defaultValue="7" className="st-input" />
          </Field>
        </ActionForm>
      </Panel>
      <Panel
        title="Grace period"
        note="Suspends the client only if it is past due and its grace has ended. Nothing does this by itself yet."
      >
        <ActionForm
          buttons={[{ label: "Check grace period", kind: "danger" }]}
          prepare={() => ({
            tenant,
            confirm: {
              title: "Check the grace period?",
              impact: [
                "If the grace has ended, the workspace is suspended and its running tasks fail for good.",
                "If not, nothing changes.",
              ],
              action: "Check and suspend",
              word: "SUSPEND",
            },
            run: async () => {
              const { suspended } = await enforceGrace(tenant);
              if (suspended) save(tenant, { status: "suspended", statusAt: Date.now() });
              return suspended
                ? "The grace had ended: suspended the workspace."
                : "Checked the grace period: nothing changed.";
            },
          })}
        />
      </Panel>
      <Panel
        title="Worker enrolment"
        note="Creating a client does this already. Use it only if the creation said the worker does not serve the client yet."
      >
        <ActionForm
          buttons={[{ label: "Enrol with the worker" }]}
          prepare={() => ({
            tenant,
            run: async () => {
              await enrolWorker(tenant);
              return "Enrolled the workspace: the worker now runs its tasks.";
            },
          })}
        />
      </Panel>
    </>
  );
}

"use client";

import { Fragment, useCallback, useEffect, useState } from "react";

import {
  enforceGrace,
  enrolWorker,
  getClientPlan,
  listPlans,
  newEntitlements,
  newSubscription,
  saveSubscription,
  setEntitlements,
  type ClientPlan,
} from "../lib/api/studio";
import { serverSaid } from "../lib/api/studio-view";
import { useStudio } from "./studio-store";
import { ActionForm, count, Field, must, Note, Panel, Pill, Skeleton, when } from "./studio-ui";
import { useGuard } from "./use-guard";

/** Reads once, and again when asked. `load` must be stable. `at` changes with every answer. */
export function useLoaded<T>(load: () => Promise<T>) {
  const { explain } = useGuard();
  const [got, setGot] = useState<{ data: T | null; problem: string | null; at: number }>({
    data: null,
    problem: null,
    at: 0,
  });
  const again = useCallback(
    () =>
      load().then(
        (data) => setGot((g) => ({ data, problem: null, at: g.at + 1 })),
        (error: unknown) => {
          const problem = serverSaid(error) ?? explain(error, "Could not be read.");
          setGot((g) => ({ data: null, problem, at: g.at + 1 }));
        },
      ),
    [load, explain],
  );
  useEffect(() => void again(), [again]);
  return { ...got, again };
}

const limit = (n: number | null) => (n === null ? "no limit" : count(n));
export const limitsText = (l: NonNullable<ClientPlan["limits"]>) =>
  `Mailboxes ${l.mailboxes_enabled ? "allowed" : "not allowed"}. Agents: ${limit(l.max_agents)}. Desktops: ${limit(l.max_desktops)}. Tasks at once: ${limit(l.max_concurrent_tasks)}.`;

function PresentPlan({ plan }: { plan: ClientPlan }) {
  const { subscription: sub, limits, workspace } = plan;
  const rows: [string, React.ReactNode][] = [
    ["Plan", sub ? <span className="st-id">{sub.plan}</span> : "None was set"],
    [
      "State",
      sub ? (
        <Pill tone={sub.state === "past_due" ? "warn" : sub.state === "canceled" ? "bad" : "ok"}>
          {sub.state.replace("_", " ")}
        </Pill>
      ) : (
        "None"
      ),
    ],
    ...(sub?.grace_until
      ? [["Grace ends", when(sub.grace_until)] as [string, React.ReactNode]]
      : []),
    ["Limits", limits ? limitsText(limits) : "None: everything is allowed."],
    [
      "Workspace",
      workspace === "active"
        ? "Open"
        : sub?.suspended_workspace
          ? "Closed by its subscription. Setting it to active opens it again."
          : "Suspended by hand. Changing the subscription does not open it.",
    ],
  ];
  return (
    <dl className="grid grid-cols-[130px_1fr] gap-x-4 gap-y-2">
      {rows.map(([label, value]) => (
        <Fragment key={label}>
          <dt className="st-muted">{label}</dt>
          <dd>{value}</dd>
        </Fragment>
      ))}
    </dl>
  );
}

export function MailboxChoice({ now = "" }: { now?: "" | "yes" | "no" }) {
  return (
    <Field label="Mailboxes">
      <select name="mailboxes" required defaultValue={now} className="st-input">
        <option value="" disabled>
          Choose
        </option>
        <option value="yes">Allowed</option>
        <option value="no">Not allowed</option>
      </select>
    </Field>
  );
}

/** Staff see and set a client's plan, features and limits. The forms start from the present values; if those could not
 * be read, nothing is preselected: a form that guessed them could change them by accident. */
export function StudioEntitlements({ tenant }: { tenant: string }) {
  const { save } = useStudio();
  const plans = useLoaded(listPlans);
  const present = useLoaded(
    useCallback(async () => {
      const plan = await getClientPlan(tenant);
      save(tenant, { status: plan.workspace, statusAt: Date.now() });
      return plan;
    }, [tenant, save]),
  );
  const reload = () => void present.again();
  const sub = present.data?.subscription;
  const limits = present.data?.limits;
  const offered = plans.data?.filter((p) => p.active || p.code === sub?.plan);
  return (
    <>
      <Panel title="Present plan">
        {present.data ? (
          <PresentPlan plan={present.data} />
        ) : present.at ? (
          <Note tone="bad">
            {present.problem ?? "The present plan could not be read."} The forms below still work,
            but they do not show the present values.
          </Note>
        ) : (
          <Skeleton />
        )}
      </Panel>
      <Panel
        title="Features and limits"
        note="Enforced by the server on the client's own requests."
      >
        <ActionForm
          buttons={[{ label: "Save limits", kind: "primary" }]}
          onDone={reload}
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
          <Fragment key={present.at}>
            <MailboxChoice
              now={present.data ? ((limits?.mailboxes_enabled ?? true) ? "yes" : "no") : undefined}
            />
            <Field label="Most active agents" hint="Empty means no limit.">
              <input
                name="max"
                inputMode="numeric"
                defaultValue={limits?.max_agents ?? ""}
                className="st-input"
              />
            </Field>
          </Fragment>
        </ActionForm>
      </Panel>
      <Panel
        title="Plan and subscription"
        note="The plan's limits are copied to the client, over the ones above."
      >
        <ActionForm
          buttons={[{ label: "Save subscription", kind: "primary" }]}
          onDone={reload}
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
                      ? `The client keeps access for ${grace_days} days from the day it became past due. Then the workspace is suspended by itself.`
                      : "If its subscription had closed the workspace, it opens again. A suspension made by hand stays.",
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
          <Fragment key={`${present.at} ${plans.at}`}>
            <Field label="Plan" hint="Plans are set under Platform Settings.">
              {offered ? (
                <select name="plan" required defaultValue={sub?.plan ?? ""} className="st-input">
                  <option value="" disabled>
                    {offered.length ? "Choose" : "No plans yet"}
                  </option>
                  {offered.map((p) => (
                    <option key={p.code} value={p.code} disabled={!p.active}>
                      {p.name} ({p.code}){p.active ? "" : ", no longer offered"}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  name="plan"
                  required
                  maxLength={50}
                  spellCheck={false}
                  defaultValue={sub?.plan}
                  className="st-input"
                />
              )}
            </Field>
            <Field label="State">
              <select name="state" required defaultValue={sub?.state ?? ""} className="st-input">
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
              <input
                name="grace"
                inputMode="numeric"
                defaultValue={sub?.grace_days ?? 7}
                className="st-input"
              />
            </Field>
          </Fragment>
        </ActionForm>
      </Panel>
      <Panel
        title="Grace period"
        note="The worker checks this by itself every few minutes. Use it only if you cannot wait."
      >
        <ActionForm
          buttons={[{ label: "Check grace period", kind: "danger" }]}
          onDone={reload}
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

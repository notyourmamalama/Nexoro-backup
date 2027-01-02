"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";

import { BackLink } from "@/components/back-link";
import { BUTTON, MAIN_BUTTON } from "@/components/knowledge-form";
import { LoadError } from "@/components/load-error";
import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import {
  changeRole,
  historyText,
  inviteMember,
  listMembers,
  personLabel,
  refusal,
  removeMember,
  ROLES,
  sendAgain,
  type People,
  type Person,
  type Role,
} from "@/lib/api/members";

type Note = { ok: boolean; text: string };
/** What the owner is about to do; nothing happens before they say yes. */
type Plan =
  | { kind: "invite"; email: string; role: Role }
  | { kind: "role"; person: Person; role: Role }
  | { kind: "remove"; person: Person };

const HOME = "/app";
const FIELD = "rounded-lg border border-(--line) bg-(--surface) px-3 py-2";

export default function MembersPage() {
  const { tenantId, me, problem } = useOffice();
  const role = me?.memberships.find((m) => m.tenant_id === tenantId)?.role;
  return (
    <main className="arrive mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <div className="flex flex-col gap-1">
        <BackLink href={`/app/${tenantId}/settings`}>Settings</BackLink>
        <h1 className="text-2xl font-semibold tracking-tight">Team members</h1>
        <p className="text-sm text-(--muted)">The people who can open this workspace.</p>
      </div>
      {role === "owner" ? (
        <Team tenantId={tenantId} myself={me?.user_id ?? ""} />
      ) : role ? (
        <p className="text-sm text-(--muted)">Only an owner can see and change the team.</p>
      ) : problem ? (
        <LoadError message={problem} />
      ) : (
        <p className="text-sm text-(--muted)">Loading…</p>
      )}
    </main>
  );
}

function Team({ tenantId, myself }: { tenantId: string; myself: string }) {
  const { explain } = useGuard();
  const { names } = useOffice();
  const [team, setTeam] = useState<People | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [inviting, setInviting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<Note | null>(null);
  const [unread, setUnread] = useState<string | null>(null);

  const load = useCallback(
    () =>
      listMembers(tenantId).then(setTeam, (e: unknown) => {
        setUnread(explain(e, "Could not load the team."));
      }),
    [tenantId, explain],
  );
  useEffect(() => void load(), [load]);

  async function run(work: () => Promise<string>) {
    setBusy(true);
    setNote(null);
    try {
      setNote({ ok: true, text: await work() });
      setInviting(false);
      await load();
    } catch (e) {
      const text = refusal(e) ?? explain(e, "That did not work.");
      if (text !== null) setNote({ ok: false, text });
    } finally {
      setPlan(null);
      setBusy(false);
    }
  }

  function carryOut(next: Plan) {
    if (next.kind === "invite")
      return run(async () => {
        const { emailed } = await inviteMember(tenantId, { email: next.email, role: next.role });
        return emailed
          ? `Invitation sent to ${next.email}.`
          : `${next.email} already has a Nexoro account and was added. No email was sent: please tell them.`;
      });
    const { person } = next;
    const name = personLabel(person.email, person.user_id);
    return run(async () => {
      if (next.kind === "role") await changeRole(tenantId, person.user_id, next.role);
      else await removeMember(tenantId, person.user_id);
      // a full load: everything kept in memory belongs to the role they had
      if (person.user_id === myself) window.location.replace(HOME);
      return next.kind === "role"
        ? `${name} is now ${next.role === "owner" ? "an" : "a"} ${next.role}.`
        : `${name} was removed.`;
    });
  }

  function check(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setNote(null);
    setPlan({
      kind: "invite",
      email: String(form.get("email") ?? "").trim(),
      role: form.get("role") === "viewer" ? "viewer" : "member",
    });
  }

  const ask = (on: Plan) => (
    <Confirm
      plan={on}
      self={on.kind !== "invite" && on.person.user_id === myself}
      busy={busy}
      onYes={() => void carryOut(on)}
      onNo={() => setPlan(null)}
    />
  );
  return (
    <>
      <p
        role={note && !note.ok ? "alert" : "status"}
        className={`text-sm empty:hidden ${note?.ok ? "text-(--muted)" : "text-red-700"}`}
      >
        {note?.text}
      </p>
      {team?.can_invite && !inviting ? (
        <button
          type="button"
          onClick={() => setInviting(true)}
          className={`${MAIN_BUTTON} self-start`}
        >
          Invite someone
        </button>
      ) : null}
      {team && !team.can_invite ? (
        <p className="text-sm text-(--muted)">Invitations are not set up yet. Ask Nexoro.</p>
      ) : null}
      {inviting ? (
        <form
          onSubmit={check}
          onChange={() => setPlan(null)}
          className="flex flex-col gap-3 text-sm"
        >
          <label className="flex flex-col gap-1.5">
            Email address
            <input
              type="email"
              name="email"
              required
              autoFocus
              maxLength={254}
              autoComplete="off"
              placeholder="colleague@company.com"
              className={FIELD}
            />
          </label>
          <label className="flex flex-col gap-1.5">
            Role
            <select name="role" defaultValue="member" className={FIELD}>
              <option value="member">Member: {ROLES.member.toLowerCase()}</option>
              <option value="viewer">Viewer: {ROLES.viewer.toLowerCase()}</option>
            </select>
          </label>
          <p className="text-xs text-(--muted)">
            You can make someone an owner after they have signed in once.
          </p>
          {plan?.kind === "invite" ? null : (
            <div className="flex gap-2">
              <button type="submit" className={MAIN_BUTTON}>
                Continue
              </button>
              <button type="button" onClick={() => setInviting(false)} className={BUTTON}>
                Cancel
              </button>
            </div>
          )}
        </form>
      ) : null}
      {plan?.kind === "invite" ? ask(plan) : null}
      {unread ? (
        <LoadError message={unread} />
      ) : !team ? (
        <p className="text-sm text-(--muted)">Loading…</p>
      ) : null}
      {team ? (
        <ul className="divide-y divide-(--line) border-y border-(--line)">
          {team.people.map((person) => {
            const name = personLabel(person.email, person.user_id);
            return (
              <li key={person.user_id} className="flex flex-col gap-3 py-3 text-sm">
                <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                  <div className="min-w-0 flex-1 basis-56">
                    <p className="font-medium break-all">
                      {names[person.user_id] ?? name}
                      {person.user_id === myself ? " (you)" : ""}
                    </p>
                    {names[person.user_id] ? (
                      <p className="text-xs break-all text-(--muted)">{name}</p>
                    ) : null}
                    {person.state === "invited" ? (
                      <p className="text-xs text-(--wait)">Invited, has not signed in yet</p>
                    ) : null}
                  </div>
                  <select
                    aria-label={`Role of ${name}`}
                    value={person.role}
                    disabled={busy}
                    onChange={(e) =>
                      setPlan({ kind: "role", person, role: e.target.value as Role })
                    }
                    className={FIELD}
                  >
                    <option value="owner" disabled={person.state !== "active"}>
                      Owner
                    </option>
                    <option value="member">Member</option>
                    <option value="viewer">Viewer</option>
                  </select>
                  {person.state === "invited" ? (
                    <button
                      type="button"
                      disabled={busy}
                      aria-label={`Send the invitation to ${name} again`}
                      onClick={() =>
                        void run(async () => {
                          await sendAgain(tenantId, person.user_id);
                          return `Invitation sent to ${name} again.`;
                        })
                      }
                      className={BUTTON}
                    >
                      Send again
                    </button>
                  ) : null}
                  <button
                    type="button"
                    disabled={busy}
                    aria-label={
                      person.user_id === myself ? "Leave this workspace" : `Remove ${name}`
                    }
                    onClick={() => setPlan({ kind: "remove", person })}
                    className={BUTTON}
                  >
                    {person.user_id === myself ? "Leave" : "Remove"}
                  </button>
                </div>
                {plan && plan.kind !== "invite" && plan.person.user_id === person.user_id
                  ? ask(plan)
                  : null}
              </li>
            );
          })}
        </ul>
      ) : null}
      {team && team.history.length > 0 ? (
        <details className="text-sm text-(--muted)">
          <summary className="cursor-pointer">Latest changes</summary>
          <ul className="mt-2 flex flex-col gap-1.5">
            {team.history.map((row) => (
              <li key={`${row.at}${row.user_id}${row.action}`} className="break-words">
                {new Date(row.at).toLocaleString()}: {historyText(row)}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </>
  );
}

function Confirm({
  plan,
  self,
  busy,
  onYes,
  onNo,
}: {
  plan: Plan;
  self: boolean;
  busy: boolean;
  onYes: () => void;
  onNo: () => void;
}) {
  const name =
    plan.kind === "invite" ? plan.email : personLabel(plan.person.email, plan.person.user_id);
  const [question, detail, yes] =
    plan.kind === "invite"
      ? [
          `Invite ${name} as ${plan.role}?`,
          "Check the address: whoever has it can look inside this workspace.",
          "Send invitation",
        ]
      : plan.kind === "remove"
        ? [
            self ? "Leave this workspace?" : `Remove ${name}?`,
            `${self ? "Your" : "Their"} access ends at once. Tasks, files and connected mailboxes stay with the company.`,
            self ? "Leave" : "Remove",
          ]
        : [
            self
              ? `Make yourself a ${plan.role}?`
              : `Make ${name} ${plan.role === "owner" ? "an" : "a"} ${plan.role}?`,
            self
              ? "You can no longer change the team. Only another owner can undo this."
              : `${ROLES[plan.role]}.`,
            "Change role",
          ];
  return (
    <div
      role="group"
      aria-label={question}
      className="flex flex-col gap-2 rounded-xl border border-(--line) px-4 py-3 text-sm"
    >
      <p className="font-medium break-words">{question}</p>
      <p className="text-(--muted)">{detail}</p>
      <div className="flex gap-2">
        <button type="button" autoFocus disabled={busy} onClick={onYes} className={MAIN_BUTTON}>
          {busy ? "One moment…" : yes}
        </button>
        <button type="button" disabled={busy} onClick={onNo} className={BUTTON}>
          Cancel
        </button>
      </div>
    </div>
  );
}

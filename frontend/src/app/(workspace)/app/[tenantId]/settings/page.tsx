"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";

import { LoadError } from "@/components/load-error";
import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import { ApiError } from "@/lib/api/client";
import { setHidden } from "@/lib/api/first-steps";
import { renameWorkspace, workspaceName } from "@/lib/api/nexoro";

const UNAVAILABLE = [
  ["Notification preferences", "Notifications appear in the bell; they cannot be tuned yet."],
];

/** The owner's form. Nothing is shown as saved before the server says so. */
function RenameForm() {
  const { tenantId, name, setName } = useOffice();
  const { explain } = useGuard();
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const next = workspaceName(String(new FormData(event.currentTarget).get("name") ?? ""));
    if (next === null) return setResult({ ok: false, text: "Use 1 to 80 characters." });
    setBusy(true);
    setResult(null);
    try {
      await renameWorkspace(tenantId, next);
      setName(next);
      setResult({ ok: true, text: "Name saved." });
    } catch (error) {
      const refused = error instanceof ApiError && error.status === 422;
      const text = refused
        ? "This name has characters that cannot be used."
        : explain(error, "Could not save the name.");
      if (text !== null) setResult({ ok: false, text });
    } finally {
      setBusy(false);
    }
  }
  return (
    <form onSubmit={(e) => void save(e)} className="mt-5 max-w-md text-sm">
      <label htmlFor="workspace-name" className="mb-1.5 block">
        Workspace name
      </label>
      <div className="flex gap-2">
        <input
          key={name}
          id="workspace-name"
          name="name"
          required
          maxLength={160}
          autoComplete="organization"
          defaultValue={name ?? ""}
          className="min-w-0 flex-1 rounded-lg border border-(--line) bg-(--surface) px-3 py-2"
        />
        <button
          type="submit"
          disabled={busy}
          className="cursor-pointer rounded-lg bg-(--accent) px-4 py-2 font-medium text-white disabled:opacity-60"
        >
          {busy ? "Saving…" : "Save"}
        </button>
      </div>
      <p role="status" className={`mt-2 min-h-5 ${result?.ok ? "text-(--muted)" : "text-red-700"}`}>
        {result?.text}
      </p>
    </form>
  );
}

/** What the platform can tell and change about this workspace today, and plainly what it cannot. */
export default function SettingsPage() {
  const { tenantId, me, name, problem } = useOffice();
  const role = me?.memberships.find((m) => m.tenant_id === tenantId)?.role;
  const links = [
    ["/settings/account", "My account", "Your name, your password and signing out everywhere."],
    ...(role === "owner"
      ? [["/settings/members", "Team members", "Invite people, change their role or remove them."]]
      : []),
    ...(role && role !== "viewer"
      ? [
          [
            "/integrations",
            "Integrations",
            "Connect or disconnect the accounts your agents may use.",
          ],
          ["/usage", "Usage", "What this workspace has used."],
        ]
      : []),
    ["/team", "AI Workforce", "Open an agent to see its skills and mailbox."],
  ];
  return (
    <main className="arrive mx-auto flex w-full max-w-3xl flex-1 flex-col gap-10 px-4 py-10">
      <h1 className="text-2xl font-semibold tracking-tight">Settings</h1>
      {problem ? <LoadError message={problem} /> : null}

      <section aria-labelledby="workspace">
        <h2 id="workspace" className="mb-3 font-medium">
          Workspace
        </h2>
        <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[8rem_1fr]">
          <dt className="text-(--muted)">Name</dt>
          <dd className="break-words">{name ?? (me && !problem ? "No name yet" : "…")}</dd>
          <dt className="text-(--muted)">Workspace id</dt>
          <dd className="font-mono text-xs break-all sm:leading-5">{tenantId}</dd>
          <dt className="text-(--muted)">Your role</dt>
          <dd className="capitalize">{role ?? "…"}</dd>
        </dl>
        {role === "owner" && me ? (
          <>
            <RenameForm />
            <Link
              href={`/app/${tenantId}`}
              onClick={() => setHidden(tenantId, me.user_id, false)}
              className="text-sm underline underline-offset-4"
            >
              Show first steps
            </Link>
          </>
        ) : null}
      </section>

      <section aria-labelledby="manage">
        <h2 id="manage" className="mb-3 font-medium">
          Manage
        </h2>
        <ul className="divide-y divide-(--line) border-y border-(--line)">
          {links.map(([path, label, detail]) => (
            <li key={path}>
              <Link
                href={`/app/${tenantId}${path}`}
                className="flex flex-col py-3 text-sm transition-colors hover:text-(--accent)"
              >
                {label}
                <span className="text-(--muted)">{detail}</span>
              </Link>
            </li>
          ))}
        </ul>
      </section>

      <section aria-labelledby="unavailable">
        <h2 id="unavailable" className="mb-3 font-medium">
          Not available yet
        </h2>
        <ul className="flex flex-col gap-3 text-sm text-(--muted)" data-testid="unavailable">
          {UNAVAILABLE.map(([label, detail]) => (
            <li key={label}>
              {label}
              <span className="block text-xs">{detail}</span>
            </li>
          ))}
        </ul>
      </section>
    </main>
  );
}

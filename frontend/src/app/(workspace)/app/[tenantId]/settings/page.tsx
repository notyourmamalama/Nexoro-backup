"use client";

import Link from "next/link";

import { useOffice } from "@/components/office-provider";

const UNAVAILABLE = [
  ["Workspace name and logo", "A workspace is identified by its id for now."],
  ["Inviting teammates", "Ask Nexoro to add someone to this workspace."],
  ["Profile and email", "Your account has no editable profile here yet."],
  ["Notification preferences", "Notifications appear in the bell; they cannot be tuned yet."],
];

/** What the platform can tell and change about this workspace today, and plainly what it cannot. */
export default function SettingsPage() {
  const { tenantId, me } = useOffice();
  const role = me?.memberships.find((m) => m.tenant_id === tenantId)?.role;
  const links = [
    ["/integrations", "Integrations", "Connect or disconnect the accounts your agents may use."],
    ["/usage", "Usage", "What this workspace has used."],
    ["/team", "AI Workforce", "Open an agent to manage its skills and mailbox."],
  ];
  return (
    <main className="arrive mx-auto flex w-full max-w-3xl flex-1 flex-col gap-10 px-4 py-10">
      <h1 className="text-2xl font-semibold tracking-tight">Settings</h1>

      <section aria-labelledby="workspace">
        <h2 id="workspace" className="mb-3 font-medium">
          Workspace
        </h2>
        <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[8rem_1fr]">
          <dt className="text-(--muted)">Workspace id</dt>
          <dd className="font-mono text-xs break-all sm:leading-5">{tenantId}</dd>
          <dt className="text-(--muted)">Your role</dt>
          <dd className="capitalize">{role ?? "…"}</dd>
          <dt className="text-(--muted)">Your account id</dt>
          <dd className="font-mono text-xs break-all sm:leading-5">{me?.user_id ?? "…"}</dd>
        </dl>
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

"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { useGuard } from "@/components/use-guard";
import { getMe, type Me } from "@/lib/api/nexoro";

/** Entry to the client workspace: one workspace opens straight away, several are listed. */
export default function WorkspaceEntry() {
  const router = useRouter();
  const { explain } = useGuard();
  const [me, setMe] = useState<Me | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getMe()
      .then((value) => {
        if (value.memberships.length === 1)
          router.replace(`/app/${value.memberships[0].tenant_id}`);
        else setMe(value);
      })
      .catch((e: unknown) => setError(explain(e, "Could not load your workspaces.")));
  }, [router, explain]);

  if (error)
    return (
      <p role="alert" className="p-8 text-red-700">
        {error}
      </p>
    );
  if (!me) return <p className="p-8 text-neutral-500">Loading your workspace…</p>;
  if (me.memberships.length === 0) {
    return (
      <p className="p-8">
        Your account is not a member of any workspace yet. Ask your owner for an invitation.
      </p>
    );
  }
  return (
    <main className="mx-auto w-full max-w-md px-4 py-16">
      <h1 className="mb-4 text-2xl font-semibold">Choose a workspace</h1>
      <ul className="flex flex-col gap-2">
        {me.memberships.map((m) => (
          <li key={m.tenant_id}>
            <Link
              href={`/app/${m.tenant_id}`}
              className="block rounded-md border border-neutral-300 px-4 py-3 hover:bg-neutral-100 dark:border-neutral-700 dark:hover:bg-neutral-900"
            >
              Workspace <span className="font-mono text-xs">{m.tenant_id.slice(0, 8)}</span> ·{" "}
              {m.role}
            </Link>
          </li>
        ))}
      </ul>
    </main>
  );
}

"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { LoadError } from "@/components/load-error";
import { NOTICE_ACTION, NoticePage } from "@/components/notice-page";
import { useGuard } from "@/components/use-guard";
import { getMe, getWorkspaceName, workspaceLabel, type Me } from "@/lib/api/nexoro";
import { signOutAndLeave } from "@/lib/auth/session";

/** Entry to the client workspace: one workspace opens straight away, several are listed. */
export default function WorkspaceEntry() {
  const router = useRouter();
  const { explain } = useGuard();
  const [me, setMe] = useState<Me | null>(null);
  const [names, setNames] = useState<Record<string, string | null>>({});
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getMe()
      .then((value) => {
        if (value.memberships.length === 1)
          router.replace(`/app/${value.memberships[0].tenant_id}`);
        else {
          setMe(value);
          for (const { tenant_id: id } of value.memberships)
            getWorkspaceName(id)
              .then((name) => setNames((all) => ({ ...all, [id]: name })))
              .catch(() => {}); // the short id is shown instead
        }
      })
      .catch((e: unknown) => setError(explain(e, "Could not load your workspaces.")));
  }, [router, explain]);

  if (error)
    return (
      <main className="p-8">
        <LoadError page message={error} />
      </main>
    );
  if (!me) return <p className="p-8 text-neutral-500">Loading your workspace…</p>;
  if (me.memberships.length === 0) {
    return (
      <NoticePage
        title="No workspace to open"
        text="You are not a member of any workspace, or yours is closed at the moment. Ask its owner. If you are the owner, ask Nexoro."
      >
        <button type="button" onClick={() => void signOutAndLeave()} className={NOTICE_ACTION}>
          Sign out
        </button>
      </NoticePage>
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
              className="block rounded-2xl border border-(--line) bg-(--surface) px-4 py-3 hover:border-(--accent) hover:shadow-(--lift)"
            >
              <span className="block font-medium break-words">
                {workspaceLabel(names[m.tenant_id], m.tenant_id)}
              </span>
              <span className="text-sm text-(--muted) capitalize">{m.role}</span>
            </Link>
          </li>
        ))}
      </ul>
    </main>
  );
}

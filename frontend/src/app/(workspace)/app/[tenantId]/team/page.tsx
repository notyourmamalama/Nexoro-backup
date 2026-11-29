"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { TeamPanel } from "@/components/agent-team";
import { useGuard } from "@/components/use-guard";
import { listAgents, type Agent } from "@/lib/api/nexoro";

function Team() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { explain } = useGuard();
  const [agents, setAgents] = useState<Agent[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listAgents(tenantId)
      .then(setAgents)
      .catch((e: unknown) => setError(explain(e, "Could not load your team.")));
  }, [tenantId, explain]);

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <Link href={`/app/${tenantId}`} className="text-sm underline">
        ← Your workspace
      </Link>
      <h1 className="text-2xl font-semibold tracking-tight">Your AI team</h1>
      <p className="text-sm text-neutral-600 dark:text-neutral-400">
        The Lead Agent receives your requests and delegates parts of them to specialists. Open an
        agent to see what it can do and what it has been working on.
      </p>
      {error ? (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {error}
        </p>
      ) : agents === null ? (
        <p className="text-sm text-neutral-500">Loading…</p>
      ) : (
        <TeamPanel tenantId={tenantId} agents={agents} />
      )}
    </main>
  );
}

export default function TeamPage() {
  return (
    <Suspense fallback={<p className="p-8 text-neutral-500">Loading…</p>}>
      <Team />
    </Suspense>
  );
}

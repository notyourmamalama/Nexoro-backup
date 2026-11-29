"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { AgentProfile } from "@/components/agent-profile";
import { useGuard } from "@/components/use-guard";
import { canManage } from "@/lib/api/agents";
import { getMe, listAgents, type Agent } from "@/lib/api/nexoro";

function Profile() {
  const { tenantId, agentId } = useParams<{ tenantId: string; agentId: string }>();
  const { explain, signedOut } = useGuard();
  const [agents, setAgents] = useState<Agent[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [role, setRole] = useState(false);
  const [owner, setOwner] = useState(false);

  useEffect(() => {
    listAgents(tenantId)
      .then(setAgents)
      .catch((e: unknown) => setError(explain(e, "Could not load this agent.")));
    // The backend enforces who may change skills; this only decides whether to show the buttons.
    getMe()
      .then((me) => {
        const r = me.memberships.find((m) => m.tenant_id === tenantId)?.role;
        setRole(canManage(r));
        setOwner(r === "owner");
      })
      .catch(() => undefined);
  }, [tenantId, explain]);

  const agent = agents?.find((a) => a.id === agentId);
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <Link href={`/app/${tenantId}/team`} className="text-sm underline">
        ← Your team
      </Link>
      {error ? (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {error}
        </p>
      ) : agents === null ? (
        <p className="text-sm text-neutral-500">Loading…</p>
      ) : agent ? (
        <AgentProfile
          tenantId={tenantId}
          agent={agent}
          agents={agents}
          signedOut={signedOut}
          canEdit={role}
          isOwner={owner}
        />
      ) : (
        <p role="alert">That agent could not be found in this workspace.</p>
      )}
    </main>
  );
}

export default function AgentProfilePage() {
  return (
    <Suspense fallback={<p className="p-8 text-neutral-500">Loading…</p>}>
      <Profile />
    </Suspense>
  );
}

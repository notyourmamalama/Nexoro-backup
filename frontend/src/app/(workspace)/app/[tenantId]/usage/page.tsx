"use client";

import { useParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import type { Part } from "@/components/dashboard-view";
import { useGuard } from "@/components/use-guard";
import { UsageView, type UsageRow } from "@/components/usage-view";
import { apiFetch } from "@/lib/api/client";

function Usage() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { explain } = useGuard();
  const [usage, setUsage] = useState<Part<UsageRow[]>>({ state: "loading" });

  useEffect(() => {
    let off = false;
    apiFetch<UsageRow[]>(`/api/v1/client/tenants/${encodeURIComponent(tenantId)}/usage/summary`)
      .then((data) => {
        if (!off) setUsage({ state: "ok", data });
      })
      .catch((e: unknown) => {
        const message = explain(e, "Could not load your usage.");
        if (!off && message) setUsage({ state: "error", message });
      });
    return () => {
      off = true;
    };
  }, [tenantId, explain]);

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-8 px-4 py-10">
      <header className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">Usage</h1>
        <p className="text-sm text-neutral-600 dark:text-neutral-400">
          Everything recorded for this workspace, all time.
        </p>
      </header>
      <UsageView usage={usage} />
    </main>
  );
}

export default function UsagePage() {
  return (
    <Suspense fallback={<p className="p-8 text-neutral-500">Loading…</p>}>
      <Usage />
    </Suspense>
  );
}

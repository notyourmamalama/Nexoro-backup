"use client";

import { useParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import { ApprovalsView, type Decide, type Inbox, type Notice } from "@/components/approvals-view";
import type { Part } from "@/components/dashboard-view";
import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import { listConnections } from "@/lib/api/agents-api";
import { ApiError } from "@/lib/api/client";
import { getMe, listAgents } from "@/lib/api/nexoro";
import { listReplies } from "@/lib/api/replies";
import {
  decideApproval,
  getApprovalScreen,
  listPendingApprovals,
  listRecentApprovals,
  listTasks,
} from "@/lib/api/tasks";

/** Everything waiting for a person: nothing here runs until an owner approves that exact content. */
function Approvals() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { explain } = useGuard();
  const { names } = useOffice();
  const [data, setData] = useState<Part<Omit<Inbox, "names">>>({ state: "loading" });
  const [notice, setNotice] = useState<Notice | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      // all or nothing: nobody should decide without the context, or approve an email from here
      const [pending, recent, replies, agents, tasks, connections, me] = await Promise.all([
        listPendingApprovals(tenantId),
        listRecentApprovals(tenantId),
        listReplies(tenantId),
        listAgents(tenantId),
        listTasks(tenantId, 200),
        listConnections(tenantId),
        getMe(),
      ]);
      const role = me.memberships.find((m) => m.tenant_id === tenantId)?.role ?? null;
      setData({
        state: "ok",
        data: {
          pending,
          recent,
          replies,
          agents,
          tasks,
          connections,
          viewer: { userId: me.user_id, role },
          now: Date.now(),
        },
      });
    } catch (e) {
      const message = explain(e, "Could not load the pending approvals.");
      if (message) setData({ state: "error", message });
    }
  }, [tenantId, explain]);

  useEffect(() => {
    const first = setTimeout(() => void load(), 0);
    const timer = setInterval(() => void load(), 5000);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [load]);

  const decide: Decide = async (approval, decision, reason) => {
    setBusy(true);
    setNotice(null);
    try {
      await decideApproval(tenantId, approval.id, decision, approval.payload_digest, reason);
      setNotice({
        kind: "ok",
        text:
          decision === "approve"
            ? "Approved. It runs when your agent picks the task up again."
            : "Rejected. Nothing will run.",
      });
    } catch (e) {
      const message =
        e instanceof ApiError && e.status === 409
          ? "This request changed, expired or was already decided. Your click did not decide it."
          : explain(e, "That decision was not recorded. Reload and check the request.");
      if (message) setNotice({ kind: "error", text: message });
    } finally {
      await load();
      setBusy(false);
    }
  };

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <h1 className="text-2xl font-semibold tracking-tight">Approvals</h1>
      <p className="text-sm text-neutral-600 dark:text-neutral-400">
        Actions your agents are waiting to take. Nothing runs until you approve exactly what is
        shown.
      </p>
      <ApprovalsView
        tenantId={tenantId}
        data={data.state === "ok" ? { ...data, data: { ...data.data, names } } : data}
        busy={busy}
        notice={notice}
        onDecide={decide}
        onScreen={(a) => getApprovalScreen(tenantId, a.id)}
      />
    </main>
  );
}

export default function ApprovalsPage() {
  return (
    <Suspense fallback={<p className="p-8 text-neutral-500">Loading…</p>}>
      <Approvals />
    </Suspense>
  );
}

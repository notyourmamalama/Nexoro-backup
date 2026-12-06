"use client";

import { useEffect, useState } from "react";

import { DashboardView, type Part } from "@/components/dashboard-view";
import { useGuard } from "@/components/use-guard";
import { TASK_ROWS } from "@/lib/api/dashboard";
import { listPendingApprovals, listTasks, type Approval, type Task } from "@/lib/api/tasks";

/** Loads the two lists separately, so one failing never blanks the other, and refreshes them like the task page. */
export function Dashboard({ tenantId }: { tenantId: string }) {
  const { explain } = useGuard();
  const [tasks, setTasks] = useState<Part<Task[]>>({ state: "loading" });
  const [approvals, setApprovals] = useState<Part<Approval[]>>({ state: "loading" });
  const [now, setNow] = useState(0);

  useEffect(() => {
    let off = false;
    function read<T>(call: Promise<T>, set: (part: Part<T>) => void, fallback: string) {
      call
        .then((data) => {
          if (off) return;
          setNow(Date.now());
          set({ state: "ok", data });
        })
        .catch((e: unknown) => {
          const message = explain(e, fallback);
          if (!off && message) set({ state: "error", message });
        });
    }
    const load = () => {
      read(listTasks(tenantId, TASK_ROWS), setTasks, "Could not load your tasks.");
      read(listPendingApprovals(tenantId), setApprovals, "Could not load approvals.");
    };
    load();
    const timer = setInterval(load, 5000);
    return () => {
      off = true;
      clearInterval(timer);
    };
  }, [tenantId, explain]);

  return <DashboardView tenantId={tenantId} tasks={tasks} approvals={approvals} now={now} />;
}

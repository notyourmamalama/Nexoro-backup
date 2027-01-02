"use client";

import { usePathname } from "next/navigation";
import {
  createContext,
  startTransition,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";

import type { Part } from "@/components/dashboard-view";
import { useGuard } from "@/components/use-guard";
import { needsDecision, TASK_ROWS } from "@/lib/api/dashboard";
import { getMe, getWorkspaceName, listAgents, type Agent, type Me } from "@/lib/api/nexoro";
import { getMarks, type Marks } from "@/lib/api/notices";
import { getNames, type Names } from "@/lib/api/people";
import { listPendingApprovals, listTasks, type Approval, type Task } from "@/lib/api/tasks";

/** Reads now, then again `every` ms after each answer: never two at once, and not while the tab is hidden.
 * Unchanged data keeps its identity, so nothing redraws. `load` must be stable. */
export function usePoll<T>(
  load: () => Promise<T>,
  fallback: string,
  every: number,
  { on = true, keep = false }: { on?: boolean; keep?: boolean } = {},
): Part<T> {
  const { explain } = useGuard();
  const [part, setPart] = useState<Part<T>>({ state: "loading" });
  useEffect(() => {
    if (!on) return;
    let off = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      if (!document.hidden) {
        try {
          const data = await load();
          if (off) return;
          const same = (p: Part<T>) =>
            p.state === "ok" && JSON.stringify(p.data) === JSON.stringify(data);
          setPart((p) => (same(p) ? p : { state: "ok", data }));
        } catch (e) {
          const message = explain(e, fallback);
          if (off || !message) return; // signed out: the sign-in page is loading
          setPart((p) => (keep && p.state === "ok" ? p : { state: "error", message }));
        }
      }
      if (!off) timer = setTimeout(tick, every);
    };
    void tick();
    return () => {
      off = true;
      clearTimeout(timer);
    };
  }, [load, fallback, every, on, keep, explain]);
  return part;
}

type Office = {
  tenantId: string;
  agents: Part<Agent[]>;
  /** the newest task records of the workspace, delegated parts included */
  tasks: Part<Task[]>;
  approvals: Part<Approval[]>;
  /** how many approvals still need a person; null while unknown */
  waiting: number | null;
  me: Me | null;
  /** why `me` or `name` could not be read; null while that is not so */
  problem: string | null;
  /** the workspace's name; null when it has none or it could not be read */
  name: string | null;
  setName: (name: string) => void;
  /** the people's own names, by user id; empty while unknown */
  names: Names;
  nameMe: (name: string) => void;
  /** what this person has seen of the notifications; null while unknown, then nothing is marked as new */
  marks: Marks | null;
  setMarks: (marks: Marks) => void;
  /** the time, to the minute; 0 until something was read */
  now: number;
};

const Context = createContext<Office | null>(null);

export function useOffice(): Office {
  const office = useContext(Context);
  if (!office) throw new Error("useOffice needs an OfficeProvider");
  return office;
}

/** One reading of the workspace for the shell and every page in it, so they always agree. */
export function OfficeProvider({
  tenantId,
  children,
}: {
  tenantId: string;
  children: React.ReactNode;
}) {
  const path = usePathname();
  const { explain } = useGuard();
  // the pages that show agents at work follow closely; elsewhere only the bell and the badge need it
  const every = path === `/app/${tenantId}` || path.endsWith("/team") ? 5000 : 20_000;
  const [now, setNow] = useState(0);
  const [me, setMe] = useState<Me | null>(null);
  const [name, setName] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [names, setNames] = useState<Names>({});
  const [marks, setMarks] = useState<Marks | null>(null);

  const readAgents = useCallback(() => listAgents(tenantId), [tenantId]);
  const readTasks = useCallback(async () => {
    const list = await listTasks(tenantId, TASK_ROWS);
    setNow(Math.floor(Date.now() / 60_000) * 60_000);
    return list;
  }, [tenantId]);
  const readApprovals = useCallback(() => listPendingApprovals(tenantId), [tenantId]);

  const read = usePoll(readAgents, "Could not load your team.", every, { keep: true });
  const tasks = usePoll(readTasks, "Could not load your tasks.", every);
  const approvals = usePoll(readApprovals, "Could not load approvals.", every);

  // as a transition, so agents that join or leave are animated (see Workforce)
  const [agents, setAgents] = useState<Part<Agent[]>>(read);
  useEffect(() => startTransition(() => setAgents(read)), [read]);

  useEffect(() => {
    getMe()
      .then(setMe)
      .catch((e: unknown) => setProblem(explain(e, "Could not load your account.")));
    getWorkspaceName(tenantId)
      .then(setName)
      .catch((e: unknown) => setProblem(explain(e, "Could not load the workspace name.")));
    getNames(tenantId)
      .then(setNames)
      .catch(() => {}); // people are shown without a name
    getMarks(tenantId)
      .then(setMarks)
      .catch(() => {}); // nothing is marked as new
  }, [tenantId, explain]);

  const value = useMemo<Office>(
    () => ({
      tenantId,
      agents,
      tasks,
      approvals,
      waiting: approvals.state === "ok" ? needsDecision(approvals.data, now).length : null,
      me,
      problem,
      name,
      setName,
      names,
      nameMe: (own) => me && setNames((known) => ({ ...known, [me.user_id]: own })),
      marks,
      setMarks,
      now,
    }),
    [tenantId, agents, tasks, approvals, me, problem, name, names, marks, now],
  );
  return <Context value={value}>{children}</Context>;
}

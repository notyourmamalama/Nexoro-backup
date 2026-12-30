import { agentStatus, type Work } from "@/lib/api/agents";
import type { Agent } from "@/lib/api/nexoro";

const TONE = {
  ok: "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300",
  busy: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300",
  off: "bg-neutral-200 text-neutral-700 dark:bg-neutral-800 dark:text-neutral-300",
};

export function StatusBadge({ agent, work }: { agent: Agent; work: Work }) {
  const s = agentStatus(agent, work);
  return <span className={`rounded-full px-2 py-0.5 text-xs ${TONE[s.tone]}`}>{s.label}</span>;
}

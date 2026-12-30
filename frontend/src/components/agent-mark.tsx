import Image from "next/image";

import { useOffice } from "@/components/office-provider";
import type { Agent } from "@/lib/api/nexoro";
import { mascot, type OfficeStatus } from "@/lib/api/office";

/** An agent's face: the Nexoro mark for the Lead, a fox mascot for a specialist. */
export function AgentMark({ agent, size }: { agent: Agent; size: number }) {
  const { agents } = useOffice();
  const off = !agent.enabled || agent.lifecycle === "retired";
  const src = agent.coordinator
    ? "/nexoro-logo.png"
    : `/agents/fox-${mascot(agents.state === "ok" ? agents.data : [], agent.id)}.webp`;
  return (
    <Image
      src={src}
      alt=""
      width={size}
      height={size}
      className={`shrink-0 ${agent.coordinator ? "rounded-full" : ""} ${off ? "opacity-50 grayscale" : ""}`}
    />
  );
}

const DOT = { busy: "bg-(--accent)", ok: "bg-(--ready)", off: "bg-(--wire)" };

/** The status in words, with a dot that moves only while the agent is working. */
export function StatusLine({ status }: { status: OfficeStatus }) {
  const waiting = status.tone === "busy" && !status.live;
  return (
    <span className="inline-flex items-center gap-2 text-xs text-(--muted)" data-live={status.live}>
      <span
        aria-hidden
        className={`size-1.5 rounded-full transition-colors duration-300 ${waiting ? "bg-(--wait)" : DOT[status.tone]} ${status.live ? "pulse" : ""}`}
      />
      <span className={status.live ? "font-medium text-(--accent)" : ""}>{status.label}</span>
    </span>
  );
}

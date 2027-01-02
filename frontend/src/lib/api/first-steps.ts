/** The first steps of a new owner. Each tick is read from what the workspace holds, never from a click on the list. */

import { listAgentTools, listChannelAgents, listChannels } from "./agents-api";
import { senders } from "./email";
import { listSources } from "./knowledge";
import type { Agent, Conversation } from "./nexoro";
import { listUsedApprovals } from "./tasks";

const EMAIL_TOOLS = [
  "agentidentity.send_message",
  "agentmail.send_message",
  "agentmail.reply_message",
  "gmail.send_message",
];

/** null: not known, because it could not be read. */
export type Facts = {
  document: boolean | null;
  emailed: boolean | null;
  /** an agent may send email from a mailbox of this workspace */
  canEmail: boolean | null;
};

async function canEmail(t: string, agents: Agent[]): Promise<boolean> {
  const channels = await listChannels(t);
  const able = await Promise.all(
    channels.map(async (c) => {
      const tools = await Promise.all(
        senders(c, await listChannelAgents(t, c.id), agents).map((a) => listAgentTools(t, a.id)),
      );
      return tools
        .flat()
        .some(
          (x) =>
            x.available &&
            EMAIL_TOOLS.includes(x.tool_id) &&
            x.connection_ids.includes(c.connection_id),
        );
    }),
  );
  return able.includes(true);
}

/** One failed reading leaves only its own fact unknown. */
export async function readFacts(t: string, agents: Agent[]): Promise<Facts> {
  const [document, emailed, can] = await Promise.all([
    listSources(t)
      .then((list) => list.some((s) => s.status === "ready"))
      .catch(() => null),
    listUsedApprovals(t)
      .then((list) => list.some((a) => EMAIL_TOOLS.includes(a.tool_id)))
      .catch(() => null),
    canEmail(t, agents).catch(() => null),
  ]);
  return { document, emailed, canEmail: can };
}

export type StepLine = {
  id: "name" | "document" | "ask" | "email";
  label: string;
  hint: string;
  state: "done" | "open" | "waiting";
  /** inside the workspace; null for the question box on the same page, and for a line that waits for Nexoro */
  path: string | null;
};

export function firstSteps(
  name: string | null,
  conversations: Conversation[],
  waitingApprovals: number,
  facts: Facts,
): { lines: StepLine[]; done: number; total: number; finished: boolean } {
  const chat = conversations.find((c) => c.message_count > 0);
  const email: StepLine =
    facts.emailed !== true && facts.canEmail === false
      ? {
          id: "email",
          label: "Approve a first email",
          hint: "Nexoro is setting up your mailbox.",
          state: "waiting",
          path: null,
        }
      : {
          id: "email",
          label: "Approve a first email",
          hint: "Press “Email this” under an answer and write to yourself. It leaves only after you approve it.",
          state: facts.emailed ? "done" : "open",
          path: waitingApprovals === 0 && chat ? `/chat/${chat.id}` : "/approvals",
        };
  const lines: StepLine[] = [
    {
      id: "name",
      label: "Name your workspace",
      hint: "Your company's name, for example.",
      state: name ? "done" : "open",
      path: "/settings",
    },
    {
      id: "document",
      label: "Add your price list or opening hours",
      hint: "Your agents answer from it. Pasting the text is enough.",
      state: facts.document ? "done" : "open",
      path: "/knowledge",
    },
    {
      id: "ask",
      label: "Ask the Lead Agent something",
      hint: "Write it in the box at the bottom of this page.",
      state: chat ? "done" : "open",
      path: null,
    },
    email,
  ];
  const counted = lines.filter((l) => l.state !== "waiting");
  const done = counted.filter((l) => l.state === "done").length;
  return { lines, done, total: counted.length, finished: done === counted.length };
}

// Whether a person hid the card, remembered in this browser.
const key = (t: string, user: string) => `nexoro.first-steps.${t}.${user}`;
const choices = new Map<string, boolean>();
const listeners = new Set<() => void>();
export function isHidden(t: string, user: string): boolean {
  const k = key(t, user);
  if (!choices.has(k)) {
    try {
      choices.set(k, window.localStorage.getItem(k) === "hidden");
    } catch {
      choices.set(k, false); // storage blocked: the choice lasts until the page is closed
    }
  }
  return choices.get(k) === true;
}
export function setHidden(t: string, user: string, hidden: boolean) {
  const k = key(t, user);
  choices.set(k, hidden);
  try {
    if (hidden) window.localStorage.setItem(k, "hidden");
    else window.localStorage.removeItem(k);
  } catch {
    // as above
  }
  listeners.forEach((f) => f());
}
export const onHiddenChange = (f: () => void) => {
  listeners.add(f);
  return () => void listeners.delete(f);
};

"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Icon } from "@/components/icon";
import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import { createConversation, sendTurn } from "@/lib/api/nexoro";

const SUGGESTIONS = [
  "Plan our launch week for the new product.",
  "Draft three social posts announcing our spring offer.",
];

/** The question box's id, for links that lead to it. */
export const ASK_BOX = "ask-lead";

/** Where the client gives the Lead Agent work. It stays in reach at the foot of the office. */
export function AskLead({ suggest }: { suggest: boolean }) {
  const { tenantId, agents } = useOffice();
  const router = useRouter();
  const { explain } = useGuard();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const lead =
    agents.state === "ok" ? agents.data.find((a) => a.coordinator && a.enabled) : undefined;

  async function open() {
    if (!lead) return;
    setBusy(true);
    setError(null);
    try {
      const conversation = await createConversation(tenantId, lead.id, "New conversation");
      router.push(`/app/${tenantId}/chat/${conversation.id}`);
    } catch (e) {
      setError(explain(e, "Could not open a conversation. Please try again."));
    } finally {
      setBusy(false); // Next keeps this page when it is left: without this, Back finds the buttons stuck
    }
  }

  async function start(event: FormEvent) {
    event.preventDefault();
    const content = text.trim();
    if (!content || !lead || busy) return;
    setBusy(true);
    setError(null);
    try {
      const conversation = await createConversation(tenantId, lead.id, content.slice(0, 60));
      const turn = await sendTurn(tenantId, conversation.id, content, crypto.randomUUID());
      setText(""); // sent: a kept page must not offer it again
      router.push(
        `/app/${tenantId}/chat/${conversation.id}${turn.task_id ? `?task=${turn.task_id}` : ""}`,
      );
    } catch (e) {
      setError(explain(e, "Could not send that. Please try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="sticky bottom-4 z-10 mx-auto flex w-full max-w-2xl flex-col gap-2">
      {suggest && lead && !text ? (
        <div className="flex flex-wrap justify-center gap-2">
          {SUGGESTIONS.map((s) => (
            <button
              key={s}
              type="button"
              onClick={() => setText(s)}
              className="cursor-pointer rounded-full border border-(--line) bg-(--surface) px-3 py-1.5 text-xs text-(--muted) transition-colors hover:text-(--ink)"
            >
              {s}
            </button>
          ))}
        </div>
      ) : null}
      <form
        onSubmit={start}
        className="flex items-end gap-1 rounded-2xl border border-(--line) bg-(--surface) p-2 shadow-(--lift) transition-colors focus-within:border-(--accent)"
      >
        <button
          type="button"
          onClick={() => void open()}
          disabled={busy || !lead}
          aria-label="Open a conversation"
          title="Open a conversation"
          className="grid size-10 shrink-0 cursor-pointer place-items-center rounded-xl text-(--muted) transition-colors hover:text-(--ink) disabled:cursor-default disabled:opacity-40"
        >
          <Icon name="chat" />
        </button>
        <textarea
          id={ASK_BOX}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              e.currentTarget.form?.requestSubmit();
            }
          }}
          rows={1}
          maxLength={4000}
          placeholder="Ask your Lead Agent…"
          aria-label="Ask your Lead Agent"
          className="field-sizing-content max-h-40 min-w-0 flex-1 resize-none bg-transparent px-1 py-2.5 text-sm outline-none"
        />
        <button
          type="submit"
          disabled={busy || !lead || !text.trim()}
          aria-label={busy ? "Sending" : "Send to the Lead Agent"}
          className="grid size-10 shrink-0 cursor-pointer place-items-center rounded-xl bg-(--accent) text-(--surface) transition-opacity disabled:cursor-default disabled:opacity-30"
        >
          <Icon name="send" />
        </button>
      </form>
      {error ? (
        <p
          role="alert"
          className="rounded-xl bg-(--surface) px-3 py-2 text-sm text-red-700 dark:text-red-400"
        >
          {error}
        </p>
      ) : null}
    </div>
  );
}

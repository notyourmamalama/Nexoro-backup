"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";

import { Chat } from "@/components/chat";
import { Icon } from "@/components/icon";
import { useGuard } from "@/components/use-guard";
import { createConversation, sendTurn, type Agent } from "@/lib/api/nexoro";
import { listChats } from "@/lib/api/chats";
import { ownChat } from "@/lib/api/office";

/** The newest conversation with this agent, or the box that starts one. */
export function AgentChat({ tenantId, agent }: { tenantId: string; agent: Agent }) {
  const { explain } = useGuard();
  const [chat, setChat] = useState<{ id: string; fresh: string | null } | null>(null);
  const [ready, setReady] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const created = useRef<string | null>(null); // kept when only the sending failed, so a retry makes no second one

  useEffect(() => {
    let off = false;
    listChats(tenantId)
      .then((all) => {
        if (off) return;
        const found = ownChat(all, agent.id);
        if (found) setChat({ id: found.id, fresh: null });
        setReady(true);
      })
      .catch((e: unknown) => {
        if (!off) setError(explain(e, "Could not load your conversations."));
      });
    return () => {
      off = true;
    };
  }, [tenantId, agent.id, explain]);

  async function start(event: FormEvent) {
    event.preventDefault();
    const content = text.trim();
    if (!content || busy) return;
    setBusy(true);
    setError(null);
    try {
      created.current ??= (await createConversation(tenantId, agent.id, content)).id;
      const turn = await sendTurn(tenantId, created.current, content, crypto.randomUUID());
      setChat({ id: created.current, fresh: turn.task_id });
      setText("");
    } catch (e) {
      setError(explain(e, "Could not send that. Please try again."));
    } finally {
      setBusy(false);
    }
  }

  function startNew() {
    created.current = null;
    setChat(null);
    setReady(true);
  }

  return (
    <section aria-label={`Chat with ${agent.name}`} className="flex h-full min-h-0 flex-col gap-3">
      <header className="flex items-center justify-between gap-2">
        <h3 className="text-sm font-medium">Chat</h3>
        {chat ? (
          <button
            type="button"
            onClick={startNew}
            className="text-xs text-(--accent) underline-offset-2 hover:underline"
          >
            New conversation
          </button>
        ) : null}
      </header>
      {!agent.enabled ? (
        <p className="text-sm text-(--muted)">This agent is switched off, so it cannot answer.</p>
      ) : chat ? (
        <Chat
          key={chat.id}
          tenantId={tenantId}
          conversationId={chat.id}
          fresh={chat.fresh}
          name={agent.name}
          inPanel
        />
      ) : (
        <>
          <p className="flex-1 text-sm text-(--muted)">
            {ready
              ? `Nothing here yet. Tell ${agent.name} what you need.`
              : error
                ? ""
                : "Loading…"}
          </p>
          {error ? (
            <p role="alert" className="text-sm text-red-700">
              {error}
            </p>
          ) : null}
          <form
            onSubmit={start}
            className="flex gap-2 rounded-2xl border border-(--line) bg-(--surface) p-2 shadow-(--lift) focus-within:border-(--accent)"
          >
            <input
              value={text}
              onChange={(e) => setText(e.target.value)}
              maxLength={4000}
              placeholder={`Message ${agent.name}…`}
              aria-label={`Message ${agent.name}`}
              className="min-w-0 flex-1 bg-transparent px-3 py-2 text-sm outline-none"
            />
            <button
              type="submit"
              disabled={!ready || busy || !text.trim()}
              aria-label={busy ? "Sending" : `Send to ${agent.name}`}
              className="grid size-10 shrink-0 place-items-center rounded-xl bg-(--accent) text-(--surface) disabled:opacity-30"
            >
              <Icon name="send" />
            </button>
          </form>
        </>
      )}
    </section>
  );
}

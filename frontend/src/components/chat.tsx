"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";

import { AnswerText } from "@/components/answer-text";
import { DraftChip, FileCard, useDrafts } from "@/components/attachments";
import { EmailAnswer } from "@/components/email-answer";
import { LoadError } from "@/components/load-error";
import { TurnProgress } from "@/components/turn-progress";
import { useGuard } from "@/components/use-guard";
import { getMe, listMessages, sendTurn, uploadsAllowed, type Message } from "@/lib/api/nexoro";
import { ACCEPT, canSend, readyIds } from "@/lib/api/files";
import { joinMessages } from "@/lib/api/chats";
import { turnTask } from "@/lib/api/timeline";

/** One conversation with one agent: its messages, each request's progress, and the box to write in. It fills the page,
 * or (`inPanel`) scrolls inside the box around it. */
export function Chat({
  tenantId,
  conversationId,
  fresh,
  name,
  inPanel = false,
  onSent,
}: {
  tenantId: string;
  conversationId: string;
  /** the task of the message that opened this conversation, when it was sent a moment ago */
  fresh: string | null;
  name: string;
  inPanel?: boolean;
  onSent?: () => void;
}) {
  const { signedOut, explain } = useGuard();
  const [messages, setMessages] = useState<Message[]>([]);
  const [owner, setOwner] = useState(false);
  const [files, setFiles] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // A turn just sent whose reply is not stored yet: its task id comes from the send itself.
  const [pending, setPending] = useState<Record<number, string>>({});
  const bottom = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const opened = useRef(false);
  const reading = useRef<{ box: Element; top: number; height: number } | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const { drafts, add, remove, clear } = useDrafts(tenantId, conversationId, signedOut);

  const refresh = useCallback(async () => {
    try {
      const newest = await listMessages(tenantId, conversationId);
      setMessages((held) => joinMessages(held, newest));
      setLoaded(true);
    } catch (e) {
      setError(explain(e, "Could not load this conversation."));
    }
  }, [tenantId, conversationId, explain]);

  useEffect(() => {
    let off = false;
    listMessages(tenantId, conversationId)
      .then((list) => {
        if (off) return;
        setMessages(list);
        setLoaded(true);
      })
      .catch((e: unknown) => {
        if (!off) setError(explain(e, "Could not load this conversation."));
      });
    return () => {
      off = true;
    };
  }, [tenantId, conversationId, explain]);
  useEffect(() => {
    let off = false;
    getMe()
      .then((me) => {
        if (!off)
          setOwner(me.memberships.some((m) => m.tenant_id === tenantId && m.role === "owner"));
      })
      .catch(() => {}); // only hides the email button; the message list reports any real problem
    return () => {
      off = true;
    };
  }, [tenantId]);
  useEffect(() => {
    let off = false;
    void uploadsAllowed(tenantId).then((allowed) => {
      if (!off) setFiles(allowed);
    });
    return () => {
      off = true;
    };
  }, [tenantId]);
  // Older messages appear above: what was being read stays where it is.
  useLayoutEffect(() => {
    const was = reading.current;
    reading.current = null;
    was?.box.scrollTo({
      top: was.top + was.box.scrollHeight - was.height,
      behavior: "instant",
    });
  }, [messages]);
  const last = messages.at(-1)?.seq ?? 0;
  useEffect(() => {
    if (inPanel) {
      // only the list moves, never the panel around it
      list.current?.scrollTo({ top: list.current.scrollHeight });
      return;
    }
    // open at the newest message; from then on follow the conversation smoothly (the page's own setting)
    bottom.current?.scrollIntoView?.({
      block: "end",
      behavior: opened.current ? "auto" : "instant",
    });
    if (last > 0) opened.current = true;
  }, [last, pending, inPanel]);

  // The conversation was opened from the workspace right after sending: show that turn's progress.
  const lastStaff = messages.map((m) => m.role).lastIndexOf("staff");
  const startedHere = fresh && lastStaff >= 0 ? { [messages[lastStaff].seq]: fresh } : {};

  async function showOlder() {
    setBusy(true);
    setError(null);
    try {
      const older = await listMessages(tenantId, conversationId, messages[0].seq);
      const box = inPanel ? list.current : document.scrollingElement;
      if (box) reading.current = { box, top: box.scrollTop, height: box.scrollHeight };
      setMessages((held) => joinMessages(older, held));
    } catch (e) {
      setError(explain(e, "Could not load older messages."));
    } finally {
      setBusy(false);
    }
  }

  async function send(event: FormEvent) {
    event.preventDefault();
    const content = text.trim();
    if (!canSend(content, drafts)) return;
    setBusy(true);
    setError(null);
    try {
      const turn = await sendTurn(
        tenantId,
        conversationId,
        content,
        crypto.randomUUID(),
        readyIds(drafts),
      );
      if (!turn.task_id) setError(`Your message is saved, but ${name} cannot answer right now.`);
      if (turn.task_id) setPending((p) => ({ ...p, [turn.message.seq]: turn.task_id as string }));
      setText("");
      clear();
      onSent?.();
      await refresh();
    } catch (e) {
      setError(explain(e, "Could not send that. Please try again."));
    } finally {
      setBusy(false);
    }
  }

  if (error && !loaded)
    return (
      <LoadError
        message={error}
        onRetry={() => {
          setError(null);
          void refresh();
        }}
      />
    );
  return (
    <>
      <div
        ref={list}
        className={`flex flex-1 flex-col gap-3 ${inPanel ? "min-h-0 overflow-y-auto overscroll-contain [scrollbar-width:thin]" : ""}`}
        aria-live="polite"
      >
        {!loaded && !error ? <p className="text-sm text-neutral-500">Loading…</p> : null}
        {loaded && messages.length === 0 ? (
          <p className="text-sm text-(--muted)">Nothing here yet. Tell {name} what you need.</p>
        ) : null}
        {messages.length > 0 && messages[0].seq > 1 ? (
          <button
            type="button"
            onClick={() => void showOlder()}
            disabled={busy}
            className="self-center rounded-xl border border-(--line) bg-(--surface) px-4 py-2 text-sm hover:border-(--accent) disabled:opacity-50"
          >
            Show older messages
          </button>
        ) : null}
        {messages.map((m, i) => {
          const mine = m.role === "staff" || m.role === "customer";
          const task = mine
            ? (pending[m.seq] ?? startedHere[m.seq] ?? turnTask(messages, i))
            : null;
          return (
            <div key={m.id} className="flex flex-col gap-2">
              <div
                data-role={m.role}
                className={`max-w-[85%] whitespace-pre-wrap rounded-lg px-3 py-2 text-sm ${
                  mine
                    ? "self-end bg-(--accent-soft)"
                    : "self-start border border-(--line) bg-(--surface)"
                }`}
              >
                {mine ? m.content : <AnswerText text={m.content} />}
              </div>
              {(m.attachments ?? []).map((f) => (
                <div key={f.id} className={mine ? "self-end" : "self-start"}>
                  <FileCard file={f} tenantId={tenantId} />
                </div>
              ))}
              {owner && m.role === "agent" ? (
                <EmailAnswer
                  tenantId={tenantId}
                  conversationId={conversationId}
                  answer={m.content}
                />
              ) : null}
              {task ? (
                <TurnProgress
                  tenantId={tenantId}
                  taskId={task}
                  onFinished={refresh}
                  onSignedOut={signedOut}
                />
              ) : null}
            </div>
          );
        })}
        <div ref={bottom} className="scroll-mb-28" /> {/* clear of the message box */}
      </div>

      {error ? (
        <p role="alert" className="text-sm text-red-700 dark:text-red-400">
          {error}
        </p>
      ) : null}
      {drafts.length > 0 ? (
        <ul aria-label="Attachments" className="flex flex-wrap gap-2">
          {drafts.map((d) => (
            <DraftChip key={d.key} draft={d} onRemove={() => remove(d.key)} />
          ))}
        </ul>
      ) : null}
      <form
        onSubmit={send}
        className={`${inPanel ? "" : "sticky bottom-4 z-10"} flex gap-2 rounded-2xl border border-(--line) bg-(--surface)/85 p-2 shadow-(--lift) backdrop-blur-md transition-colors focus-within:border-(--accent)`}
      >
        <input
          ref={picker}
          type="file"
          accept={ACCEPT}
          multiple
          hidden
          aria-label="Attach PDF or text files"
          onChange={(e) => {
            if (e.target.files) void add(e.target.files);
            e.target.value = "";
          }}
        />
        {files ? (
          <button
            type="button"
            onClick={() => picker.current?.click()}
            aria-label="Attach a file"
            title="Attach a PDF or text file"
            className="rounded-md border border-neutral-300 px-3 py-2 dark:border-neutral-700"
          >
            📎
          </button>
        ) : null}
        <input
          value={text}
          onChange={(e) => setText(e.target.value)}
          maxLength={4000}
          placeholder={`Message ${name}…`}
          aria-label={`Message ${name}`}
          className="min-w-0 flex-1 bg-transparent px-3 py-2 text-sm outline-none"
        />
        <button
          type="submit"
          disabled={busy || !canSend(text, drafts)}
          className="rounded-md bg-neutral-900 px-4 py-2 text-white disabled:opacity-50 dark:bg-neutral-100 dark:text-neutral-900"
        >
          Send
        </button>
      </form>
    </>
  );
}

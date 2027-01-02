"use client";

import { useState, type FormEvent } from "react";

import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import { chatName, deleteChat, renameChat } from "@/lib/api/chats";
import { ApiError } from "@/lib/api/client";
import { workspaceName, type Conversation } from "@/lib/api/nexoro";

const BUTTON = "min-h-10 rounded-xl border px-3 py-2 text-xs disabled:opacity-50";
const QUIET = `${BUTTON} border-(--line) bg-(--surface) text-(--ink) hover:border-(--accent)`;

/** A chat's name and agent; owners and members rename it, owners delete it. The server checks both again. */
export function ChatHead({
  tenantId,
  chat,
  agent,
  onRenamed,
  onDeleted,
}: {
  tenantId: string;
  chat: Conversation;
  agent: string | null;
  onRenamed: (chat: Conversation) => void;
  onDeleted: () => void;
}) {
  const { me } = useOffice();
  const { explain } = useGuard();
  const [doing, setDoing] = useState<"rename" | "delete" | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const role = me?.memberships.find((m) => m.tenant_id === tenantId)?.role;

  const show = (next: typeof doing) => {
    setDoing(next);
    setProblem(null);
  };
  async function run(work: () => Promise<void>, fallback: string) {
    setBusy(true);
    setProblem(null);
    try {
      await work();
    } catch (e) {
      const refused = e instanceof ApiError && e.status === 422;
      setProblem(refused ? "This name has characters that cannot be used." : explain(e, fallback));
    } finally {
      setBusy(false);
    }
  }
  function rename(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const title = workspaceName(String(new FormData(event.currentTarget).get("name") ?? "")); // the same rule
    if (title === null) return setProblem("Use 1 to 80 characters.");
    void run(async () => {
      onRenamed(await renameChat(tenantId, chat.id, title));
      setDoing(null);
    }, "Could not save the name.");
  }

  return (
    <header className="flex flex-col gap-2 border-b border-(--line) pb-4">
      {doing === "rename" ? (
        <form onSubmit={rename} className="flex flex-wrap gap-2">
          <input
            name="name"
            autoFocus
            required
            maxLength={160}
            defaultValue={chat.title ?? ""}
            aria-label="Name of this chat"
            className="min-w-0 flex-1 basis-56 rounded-xl border border-(--line) bg-(--surface) px-3 py-2 text-sm"
          />
          <button
            type="submit"
            disabled={busy}
            className={`${BUTTON} border-(--accent) bg-(--accent) text-white`}
          >
            {busy ? "Saving…" : "Save"}
          </button>
          <button type="button" disabled={busy} onClick={() => show(null)} className={QUIET}>
            Cancel
          </button>
        </form>
      ) : (
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0 flex-1 basis-56">
            <h1 className="font-medium wrap-anywhere">{chatName(chat)}</h1>
            {agent ? <p className="text-sm text-(--muted)">With {agent}</p> : null}
          </div>
          {doing === null ? (
            <div className="flex gap-2">
              {role === "owner" || role === "member" ? (
                <button type="button" onClick={() => show("rename")} className={QUIET}>
                  Rename
                </button>
              ) : null}
              {role === "owner" ? (
                <button
                  type="button"
                  onClick={() => show("delete")}
                  className={`${BUTTON} border-(--line) bg-(--surface) text-red-700 hover:border-red-700`}
                >
                  Delete
                </button>
              ) : null}
            </div>
          ) : null}
        </div>
      )}
      {doing === "delete" ? (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <p role="status" className="basis-full">
            Delete this chat for good? Its messages and files cannot be brought back. Tasks that
            came from it stay, with their results.
          </p>
          <button
            type="button"
            disabled={busy}
            onClick={() =>
              void run(async () => {
                await deleteChat(tenantId, chat.id);
                onDeleted();
              }, "Could not delete this chat.")
            }
            className={`${BUTTON} border-red-700 bg-red-700 text-white hover:bg-red-800`}
          >
            {busy ? "Deleting…" : "Yes, delete it"}
          </button>
          <button
            type="button"
            autoFocus
            disabled={busy}
            onClick={() => show(null)}
            className={QUIET}
          >
            Keep it
          </button>
        </div>
      ) : null}
      {problem ? (
        <p role="alert" className="text-sm text-red-700">
          {problem}
        </p>
      ) : null}
    </header>
  );
}

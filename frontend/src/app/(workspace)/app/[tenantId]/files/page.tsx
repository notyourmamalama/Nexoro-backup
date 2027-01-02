"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { FileCard } from "@/components/attachments";
import { LoadError } from "@/components/load-error";
import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import type { FileInfo } from "@/lib/api/files";
import { chatName, listChats } from "@/lib/api/chats";
import { listFiles, type Conversation } from "@/lib/api/nexoro";

// The API lists files one conversation at a time, so this page looks through a few of them per step.
const STEP = 8;
type Group = { conversation: Conversation; files: FileInfo[] };

/** Documents given to the office and reports it produced, by conversation. */
export default function FilesPage() {
  const { tenantId } = useOffice();
  const { explain } = useGuard();
  const [conversations, setConversations] = useState<Conversation[] | null>(null);
  const [groups, setGroups] = useState<Group[]>([]);
  const [looked, setLooked] = useState(0);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const look = useCallback(
    (list: Conversation[], from: number) =>
      Promise.all(
        list.slice(from, from + STEP).map(async (conversation) => ({
          conversation,
          files: (await listFiles(tenantId, conversation.id)).filter((f) => f.status !== "removed"),
        })),
      ),
    [tenantId],
  );

  useEffect(() => {
    let off = false;
    (async () => {
      try {
        const list = await listChats(tenantId);
        const found = await look(list, 0);
        if (off) return;
        setConversations(list);
        setGroups(found);
        setLooked(STEP);
        setError(null);
      } catch (e) {
        if (!off) setError(explain(e, "Could not load your files."));
      }
      if (!off) setBusy(false);
    })();
    return () => {
      off = true;
    };
  }, [tenantId, look, explain]);

  async function more() {
    if (!conversations) return;
    setBusy(true);
    setError(null);
    try {
      const found = await look(conversations, looked);
      setGroups((g) => [...g, ...found]);
      setLooked((n) => n + STEP);
    } catch (e) {
      setError(explain(e, "Could not load more files."));
    } finally {
      setBusy(false);
    }
  }

  const withFiles = groups.filter((g) => g.files.length > 0);
  const left = conversations ? Math.max(0, conversations.length - looked) : 0;
  return (
    <main className="arrive mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <header className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">Files</h1>
        <p className="text-sm text-(--muted)">
          Reports your agents made and documents from your conversations.
        </p>
      </header>
      {withFiles.map(({ conversation, files }) => (
        <section key={conversation.id} className="flex flex-col gap-2">
          <h2 className="text-sm font-medium">
            <Link
              href={`/app/${tenantId}/chat/${conversation.id}`}
              className="underline-offset-4 hover:underline"
            >
              {chatName(conversation)}
            </Link>
          </h2>
          {files.map((f) => (
            <FileCard key={f.id} file={f} tenantId={tenantId} />
          ))}
        </section>
      ))}
      {conversations && withFiles.length === 0 ? (
        <p className="text-sm text-(--muted)">
          {left > 0
            ? `No files in your ${looked} newest conversations.`
            : "No files yet. Ask your Lead Agent for a report, and it appears here."}
        </p>
      ) : null}
      {error ? <LoadError message={error} /> : null}
      {busy ? (
        <p className="text-sm text-(--muted)">Loading…</p>
      ) : left > 0 ? (
        <button
          type="button"
          onClick={() => void more()}
          className="cursor-pointer self-start rounded-xl border border-(--line) px-4 py-2 text-sm hover:bg-neutral-100"
        >
          Look in {Math.min(left, STEP)} older conversations
        </button>
      ) : null}
    </main>
  );
}

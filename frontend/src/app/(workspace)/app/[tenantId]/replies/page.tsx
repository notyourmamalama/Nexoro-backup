"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { UnresolvedDrafts } from "@/components/unresolved-drafts";
import { useGuard } from "@/components/use-guard";
import { listReplies } from "@/lib/api/replies";
import { listState, type ReplyProposal } from "@/lib/api/reply-view";

/** Proposed replies waiting for a person: nothing here is sent until someone approves its exact content. */
function Replies() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { explain } = useGuard();
  const [items, setItems] = useState<ReplyProposal[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listReplies(tenantId)
      .then(setItems)
      .catch((e: unknown) => setError(explain(e, "Could not load the proposed replies.")));
  }, [tenantId, explain]);

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <Link href={`/app/${tenantId}`} className="text-sm underline">
        ← Your workspace
      </Link>
      <h1 className="text-2xl font-semibold tracking-tight">Replies to review</h1>
      <p className="text-sm text-neutral-600 dark:text-neutral-400">
        Your agents prepare replies. Nothing is sent until you approve the exact message.
      </p>
      {error ? (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {error}
        </p>
      ) : items === null ? (
        <p className="text-sm text-neutral-500">Loading…</p>
      ) : items.length === 0 ? (
        <p className="text-sm text-neutral-500">Nothing to review.</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {items.map((r) => (
            <li key={r.id}>
              <Link
                href={`/app/${tenantId}/replies/${r.id}`}
                className="flex flex-col gap-1 rounded-lg border border-neutral-300 px-4 py-3 hover:bg-neutral-50 dark:border-neutral-700 dark:hover:bg-neutral-900"
              >
                <span className="font-medium">{r.subject}</span>
                <span className="text-sm text-neutral-600 dark:text-neutral-400">
                  To {r.recipient} · {listState(r, items)}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      <UnresolvedDrafts tenantId={tenantId} />
    </main>
  );
}

export default function RepliesPage() {
  return (
    <Suspense fallback={<p className="p-8 text-neutral-500">Loading…</p>}>
      <Replies />
    </Suspense>
  );
}

"use client";

import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { Suspense } from "react";

import { Chat } from "@/components/chat";

function Conversation() {
  const { tenantId, conversationId } = useParams<{ tenantId: string; conversationId: string }>();
  const fresh = useSearchParams().get("task");
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-4 px-4 pt-6 pb-4">
      <header className="flex items-center justify-between">
        <Link href={`/app/${tenantId}`} className="text-sm underline">
          ← Workspace
        </Link>
        <h1 className="font-medium">Lead Agent</h1>
      </header>
      <Chat
        tenantId={tenantId}
        conversationId={conversationId}
        fresh={fresh}
        name="the Lead Agent"
      />
    </main>
  );
}

export default function ChatPage() {
  return (
    <Suspense fallback={<p className="p-8 text-neutral-500">Loading…</p>}>
      <Conversation />
    </Suspense>
  );
}

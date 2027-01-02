"use client";

import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import { BackLink } from "@/components/back-link";
import { Chat } from "@/components/chat";
import { ChatHead } from "@/components/chat-head";
import { useOffice } from "@/components/office-provider";
import { getChat } from "@/lib/api/chats";
import type { Conversation } from "@/lib/api/nexoro";

function OpenChat() {
  const { tenantId, conversationId } = useParams<{ tenantId: string; conversationId: string }>();
  const { agents } = useOffice();
  const router = useRouter();
  const fresh = useSearchParams().get("task");
  const [chat, setChat] = useState<Conversation | null>(null);
  const read = useCallback(
    () => getChat(tenantId, conversationId).then(setChat, () => {}), // the message list reports any real problem
    [tenantId, conversationId],
  );
  useEffect(() => void read(), [read]);
  const agent = agents.state === "ok" ? agents.data.find((a) => a.id === chat?.agent_id) : null;
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-4 px-4 pt-6 pb-4">
      <BackLink href={`/app/${tenantId}/chats`}>Chats</BackLink>
      {chat ? (
        <ChatHead
          tenantId={tenantId}
          chat={chat}
          agent={agent?.name ?? null}
          onRenamed={setChat}
          onDeleted={() => router.replace(`/app/${tenantId}/chats`)}
        />
      ) : null}
      <Chat
        tenantId={tenantId}
        conversationId={conversationId}
        fresh={fresh}
        name={agent?.name ?? "the agent"}
        onSent={chat?.title ? undefined : read}
      />
    </main>
  );
}

export default function ChatPage() {
  return (
    <Suspense fallback={<p className="p-8 text-neutral-500">Loading…</p>}>
      <OpenChat />
    </Suspense>
  );
}

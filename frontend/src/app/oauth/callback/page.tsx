"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { NOTICE_ACTION, NoticePage } from "@/components/notice-page";
import { useGuard } from "@/components/use-guard";
import { ApiError, apiFetch } from "@/lib/api/client";
import { PENDING_TENANT, failureText, readCallback } from "@/lib/api/oauth";

/** The OAuth redirect address (``…/oauth/callback``). */
export default function OAuthCallbackPage() {
  const { explain } = useGuard();
  const [message, setMessage] = useState("Finishing the connection…");
  const [back, setBack] = useState("/app");
  const done = useRef(false); // a code works once; React may run this effect twice

  useEffect(() => {
    if (done.current) return;
    done.current = true;
    const answer = readCallback(window.location.search);
    window.history.replaceState(null, "", "/oauth/callback"); // no code left in the address or history
    const tenantId = window.sessionStorage.getItem(PENDING_TENANT);
    window.sessionStorage.removeItem(PENDING_TENANT);
    const home = tenantId ? `/app/${encodeURIComponent(tenantId)}/integrations` : "/app";

    void (async () => {
      setBack(home);
      if (answer.kind === "denied")
        return setMessage("Access was not given, so nothing was connected.");
      if (answer.kind === "invalid" || !tenantId)
        return setMessage("This sign-in cannot be finished. Start again from Integrations.");
      try {
        await apiFetch(
          `/api/v1/client/tenants/${encodeURIComponent(tenantId)}/connections/oauth/complete`,
          { method: "POST", body: { state: answer.state, code: answer.code } },
        );
        window.location.replace(home);
      } catch (e) {
        const text = explain(e, "Could not finish the connection.");
        const api = e instanceof ApiError ? e : null;
        if (text) setMessage(failureText(api?.status ?? null, text, api?.code));
      }
    })();
  }, [explain]);

  return (
    <NoticePage title="Connect an account" text={message}>
      <Link href={back} className={NOTICE_ACTION}>
        Back to Integrations
      </Link>
    </NoticePage>
  );
}

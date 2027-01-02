"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { SignInError, acceptInvite, inviteTokens } from "@/lib/auth/session";

const MIN_LENGTH = 8;

export default function AcceptInvitePage() {
  const router = useRouter();
  const tokens = useRef<ReturnType<typeof inviteTokens>>(null);
  const [state, setState] = useState<"checking" | "ready" | "expired">("checking");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    tokens.current = inviteTokens(window.location.hash);
    window.history.replaceState(null, "", window.location.pathname); // the tokens leave the address bar and history
    setState(typeof tokens.current === "object" && tokens.current ? "ready" : "expired");
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const invite = tokens.current;
    if (!invite || invite === "expired") return;
    if (password.length < MIN_LENGTH) return setError(`Use at least ${MIN_LENGTH} characters.`);
    setBusy(true);
    setError(null);
    try {
      await acceptInvite(invite.accessToken, invite.refreshToken, password);
      setPassword("");
      router.replace("/app");
    } catch (e) {
      setError(
        e instanceof SignInError ? e.message : "Could not set the password. Please try again.",
      );
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto flex w-full max-w-sm flex-1 flex-col justify-center gap-6 px-4 py-16">
      <h1 className="text-2xl font-semibold tracking-tight">Welcome to Nexoro</h1>
      {state === "checking" ? <p className="text-sm">Checking your invitation…</p> : null}
      {state === "expired" ? (
        <p role="alert" className="rounded-md border border-amber-400 p-3 text-sm">
          This invitation link is not valid or has expired. Ask the person who invited you to send a
          new one.
        </p>
      ) : null}
      {state === "ready" ? (
        <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3">
          <label className="flex flex-col gap-1 text-sm">
            Choose a password
            <input
              type="password"
              required
              minLength={MIN_LENGTH}
              autoComplete="new-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="rounded-md border border-neutral-300 bg-transparent px-3 py-2 dark:border-neutral-700"
            />
          </label>
          {error ? (
            <p role="alert" className="text-sm text-red-700 dark:text-red-400">
              {error}
            </p>
          ) : null}
          <button
            type="submit"
            disabled={busy}
            className="rounded-md bg-neutral-900 px-4 py-2 text-white disabled:opacity-60 dark:bg-neutral-100 dark:text-neutral-900"
          >
            {busy ? "Saving…" : "Set password and continue"}
          </button>
        </form>
      ) : null}
    </main>
  );
}

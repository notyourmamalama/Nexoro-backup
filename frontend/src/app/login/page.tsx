"use client";

import { useRouter } from "next/navigation";
import { useState, useSyncExternalStore, type FormEvent } from "react";

import { authMode } from "@/lib/config";
import { SignInError, signInDev, signInWithPassword, signOutNotice } from "@/lib/auth/session";

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const notice = useSyncExternalStore(
    () => () => {},
    () => signOutNotice(window.location.search),
    () => null,
  );

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (authMode === "dev") await signInDev();
      else await signInWithPassword(email.trim(), password);
      // Next keeps this page's state when it is left: without this the button comes back stuck and the password filled in.
      setPassword("");
      setBusy(false);
      router.replace("/app");
    } catch (e) {
      setError(e instanceof SignInError ? e.message : "Could not sign in. Please try again.");
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto flex w-full max-w-sm flex-1 flex-col justify-center gap-6 px-4 py-16">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Sign in to Nexoro</h1>
        <p className="text-sm text-neutral-600 dark:text-neutral-400">
          Your AI workforce, one conversation away.
        </p>
      </header>
      {notice ? (
        <p role="alert" className="rounded-md border border-amber-400 p-3 text-sm">
          {notice}
        </p>
      ) : null}
      <form onSubmit={submit} className="flex flex-col gap-3">
        {authMode === "supabase" ? (
          <>
            <label className="flex flex-col gap-1 text-sm">
              Email
              <input
                type="email"
                required
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="rounded-md border border-neutral-300 bg-transparent px-3 py-2 dark:border-neutral-700"
              />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              Password
              <input
                type="password"
                required
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="rounded-md border border-neutral-300 bg-transparent px-3 py-2 dark:border-neutral-700"
              />
            </label>
          </>
        ) : (
          <p className="rounded-md border border-amber-400 p-3 text-sm">
            Local development sign-in: continue as the seeded demo user of the dev stack.
          </p>
        )}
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
          {busy ? "Signing in…" : authMode === "dev" ? "Continue as demo user" : "Sign in"}
        </button>
      </form>
    </main>
  );
}

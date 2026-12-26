"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import {
  acceptInvite,
  CodeNeededError,
  inviteTokens,
  SignInError,
  type Tokens,
} from "@/lib/auth/session";

import { SecondStep } from "./second-step";
import {
  Brand,
  DESTINATIONS,
  Note,
  PasswordField,
  Submit,
  type Destination,
} from "./sign-in-parts";

const MIN_LENGTH = 8;

/** Where the emailed reset link lands: choose a new password, then go on signed in. */
export function ResetPassword({ to }: { to: Destination }) {
  const router = useRouter();
  const { home, signIn } = DESTINATIONS[to];
  const tokens = useRef<ReturnType<typeof inviteTokens>>(null);
  const [state, setState] = useState<"checking" | "ready" | "expired">("checking");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [codeFor, setCodeFor] = useState<string | null>(null); // the link's token, while its code is missing

  useEffect(() => {
    tokens.current ??= inviteTokens(window.location.hash, "recovery");
    window.history.replaceState(null, "", window.location.pathname); // the tokens leave the address bar and history
    setState(typeof tokens.current === "object" && tokens.current ? "ready" : "expired");
  }, []);

  async function save(link: Tokens) {
    setBusy(true);
    setError(null);
    try {
      await acceptInvite(link.accessToken, link.refreshToken, password);
      tokens.current = "expired"; // used: coming back to this page must not offer it again
      setState("expired");
      setPassword("");
      router.replace(home);
    } catch (e) {
      if (e instanceof CodeNeededError) setCodeFor(link.accessToken);
      else
        setError(
          e instanceof SignInError ? e.message : "Could not set the password. Please try again.",
        );
    }
    setBusy(false);
  }

  if (codeFor)
    return (
      <SecondStep
        to={to}
        accessToken={() => Promise.resolve(codeFor)}
        onDone={(verified) => {
          tokens.current = verified;
          setCodeFor(null);
          return save(verified);
        }}
        onBack={() => router.replace(signIn)}
      />
    );

  return (
    <div className="lg-view">
      <Brand to={to} />
      <header>
        <h1>Choose a new password.</h1>
        {state === "checking" ? <p>Checking your link…</p> : null}
        {state === "ready" ? <p>Use at least {MIN_LENGTH} characters.</p> : null}
      </header>
      {state === "ready" ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            const link = tokens.current;
            if (link && link !== "expired") void save(link);
          }}
        >
          <PasswordField
            label="New password"
            minLength={MIN_LENGTH}
            autoComplete="new-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          {error ? <Note kind="error">{error}</Note> : null}
          <Submit busy={busy ? "Saving…" : null}>Set password and continue</Submit>
        </form>
      ) : null}
      {state === "expired" ? (
        <Note kind="info">This reset link is not valid or has expired. Ask for a new one.</Note>
      ) : null}
      <Link href={signIn} className="lg-link lg-back">
        Back to sign in
      </Link>
    </div>
  );
}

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

const WORDS = {
  recovery: {
    title: "Choose a new password.",
    checking: "Checking your link…",
    expired: "This reset link is not valid or has expired. Ask for a new one.",
  },
  invite: {
    title: "Welcome to Nexoro.",
    checking: "Checking your invitation…",
    expired:
      "This invitation is not valid or has expired. Ask the person who invited you to send a new one.",
  },
};

/** Where the emailed link lands, for a reset or an invitation: choose a password, then go on signed in. */
export function ResetPassword({
  to,
  link: kind = "recovery",
}: {
  to: Destination;
  link?: keyof typeof WORDS;
}) {
  const router = useRouter();
  const { home, signIn } = DESTINATIONS[to];
  const tokens = useRef<ReturnType<typeof inviteTokens>>(null);
  const [state, setState] = useState<"checking" | "ready" | "expired">("checking");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [codeFor, setCodeFor] = useState<string | null>(null); // the link's token, while its code is missing

  useEffect(() => {
    tokens.current ??= inviteTokens(window.location.hash, kind);
    window.history.replaceState(null, "", window.location.pathname); // the tokens leave the address bar and history
    setState(typeof tokens.current === "object" && tokens.current ? "ready" : "expired");
  }, [kind]);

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
        <h1>{WORDS[kind].title}</h1>
        {state === "checking" ? <p>{WORDS[kind].checking}</p> : null}
        {state === "ready" ? (
          <p>
            {kind === "invite" ? "Choose a password. " : ""}Use at least {MIN_LENGTH} characters.
          </p>
        ) : null}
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
            label={kind === "invite" ? "Password" : "New password"}
            minLength={MIN_LENGTH}
            autoComplete="new-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          {error ? <Note kind="error">{error}</Note> : null}
          <Submit busy={busy ? "Saving…" : null}>Set password and continue</Submit>
        </form>
      ) : null}
      {state === "expired" ? <Note kind="info">{WORDS[kind].expired}</Note> : null}
      <Link href={signIn} className="lg-link lg-back">
        Back to sign in
      </Link>
    </div>
  );
}

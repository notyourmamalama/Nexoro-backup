"use client";

import { useRouter } from "next/navigation";
import { startTransition, useState, useSyncExternalStore, type FormEvent } from "react";

import {
  codeAsked,
  keepTokens,
  requestPasswordReset,
  SignInError,
  signInDev,
  signInWithPassword,
  signOut,
  signOutNotice,
  validAccessToken,
} from "@/lib/auth/session";
import { authMode } from "@/lib/config";

import { SecondStep } from "./second-step";
import {
  Brand,
  DESTINATIONS,
  Field,
  Note,
  PasswordField,
  Submit,
  type Destination,
} from "./sign-in-parts";

/** "Remember me" keeps the email address only: closing the tab still ends the session. */
const emailKey = (to: Destination) => `nexoro.email.${to}`;

function savedEmail(to: Destination): string {
  try {
    return window.localStorage.getItem(emailKey(to)) ?? "";
  } catch {
    return "";
  }
}

function saveEmail(to: Destination, email: string | null): void {
  try {
    if (email) window.localStorage.setItem(emailKey(to), email);
    else window.localStorage.removeItem(emailKey(to));
  } catch {
    // storage blocked: nothing is remembered
  }
}

const never = () => () => {};

export function SignIn({ to }: { to: Destination }) {
  const router = useRouter();
  const { home, signIn, lead, hint, support } = DESTINATIONS[to];
  const saved = useSyncExternalStore(
    never,
    () => savedEmail(to),
    () => "",
  );
  const notice = useSyncExternalStore(
    never,
    () => signOutNotice(window.location.search),
    () => null,
  );
  const asked = useSyncExternalStore(
    never,
    () => codeAsked(window.location.search),
    () => false,
  );
  const [codeStep, setCodeStep] = useState<boolean | null>(null);
  const [typed, setTyped] = useState<string | null>(null);
  const [remembered, setRemembered] = useState<boolean | null>(null);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [forgot, setForgot] = useState(false);
  const [sentTo, setSentTo] = useState<string | null>(null);
  const email = typed ?? saved;
  const remember = remembered ?? saved !== "";

  function show(reset: boolean) {
    setForgot(reset);
    setError(null);
    setSentTo(null);
    setPassword("");
  }

  async function attempt(work: () => Promise<void>, fallback: string) {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (e) {
      setError(e instanceof SignInError ? e.message : fallback);
    }
    setBusy(false);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void attempt(async () => {
      if (authMode === "dev") await signInDev();
      else {
        const codeNext = await signInWithPassword(email.trim(), password);
        saveEmail(to, remember ? email.trim() : null);
        if (codeNext) {
          setPassword("");
          setCodeStep(true);
          return;
        }
      }
      // Next keeps this page's state when it is left: without this the password would come back filled in.
      setPassword("");
      router.replace(home);
    }, "Could not sign in. Please try again.");
  }

  function sendLink(event: FormEvent) {
    event.preventDefault();
    void attempt(async () => {
      await requestPasswordReset(email.trim(), `${window.location.origin}${signIn}/reset`);
      setSentTo(email.trim());
    }, "The reset link could not be sent. Please try again.");
  }

  const emailField = (
    <Field
      label="Email address"
      type="email"
      required
      autoComplete="username"
      value={email}
      onChange={(e) => setTyped(e.target.value)}
    />
  );

  if (codeStep ?? asked)
    return (
      <SecondStep
        to={to}
        accessToken={validAccessToken}
        onDone={(tokens) => {
          keepTokens(tokens);
          startTransition(() => {
            router.replace(home);
            setCodeStep(false); // for whoever comes back to this page
          });
        }}
        onBack={() => {
          void signOut(); // the password alone must not leave a session behind
          setCodeStep(false);
        }}
      />
    );

  if (forgot)
    return (
      <div key="forgot" className="lg-view">
        <Brand to={to} />
        <header>
          <h1>Reset your password.</h1>
          <p>We’ll email you a link to choose a new one.</p>
        </header>
        <form onSubmit={sendLink}>
          {emailField}
          {error ? <Note kind="error">{error}</Note> : null}
          {sentTo ? (
            <Note kind="info">
              If {sentTo} has an account, a reset link is on its way. Check your spam folder too.
            </Note>
          ) : null}
          <Submit busy={busy ? "Sending…" : null}>Send reset link</Submit>
        </form>
        <button type="button" className="lg-link lg-back" onClick={() => show(false)}>
          Back to sign in
        </button>
      </div>
    );

  return (
    <div key="sign-in" className="lg-view">
      <Brand to={to} />
      <header>
        <h1>Welcome back.</h1>
        <p>{lead}</p>
        <p className="lg-hint">{hint}</p>
      </header>
      {notice ? <Note kind="info">{notice}</Note> : null}
      <form onSubmit={submit}>
        {authMode === "supabase" ? (
          <>
            {emailField}
            <PasswordField
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
            <div className="lg-row">
              <label className="lg-check" title="Saves your email address on this device">
                <input
                  type="checkbox"
                  checked={remember}
                  onChange={(e) => setRemembered(e.target.checked)}
                />
                Remember me
              </label>
              <button type="button" className="lg-link" onClick={() => show(true)}>
                Forgot password?
              </button>
            </div>
          </>
        ) : (
          <Note kind="info">
            Local development sign-in: continue as the seeded demo user of the dev stack.
          </Note>
        )}
        {error ? <Note kind="error">{error}</Note> : null}
        <Submit busy={busy ? "Signing in…" : null}>
          {authMode === "dev" ? "Continue as demo user" : "Sign in"}
        </Submit>
      </form>
      <footer>
        <p>{support}</p>
        <p className="lg-motto">Work smarter. Or just let Nexoro work.</p>
      </footer>
    </div>
  );
}

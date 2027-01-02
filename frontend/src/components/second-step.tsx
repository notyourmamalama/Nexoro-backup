"use client";

import Image from "next/image";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { openSecondStep, sendCode, SignInError, type SecondStep as Step } from "@/lib/auth/session";

import { Brand, Field, Note, Submit, type Destination } from "./sign-in-parts";

const text = (error: unknown) =>
  error instanceof SignInError ? error.message : "Something went wrong. Please try again.";

/** The code from an authenticator app, after the password. Without an app yet, it is set up here first. */
export function SecondStep({
  to,
  accessToken,
  onDone,
  onBack,
}: {
  to: Destination;
  accessToken: () => Promise<string | null>;
  onDone: (tokens: { accessToken: string; refreshToken: string | null }) => void | Promise<void>;
  onBack: () => void;
}) {
  const opened = useRef<Promise<Step> | null>(null);
  const [step, setStep] = useState<Step | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function token(): Promise<string> {
    const found = await accessToken();
    if (!found) throw new SignInError("Your sign-in has expired. Go back and sign in again.");
    return found;
  }

  useEffect(() => {
    // Once, even when effects run twice: opening it again would replace the QR code on the screen.
    opened.current ??= token().then(openSecondStep);
    opened.current.then(setStep, (e: unknown) => setError(text(e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- see above
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!step) return;
    setBusy(true);
    setError(null);
    try {
      await onDone(await sendCode(await token(), step.factorId, code));
    } catch (e) {
      setError(text(e));
      setCode("");
      setBusy(false);
    }
  }

  return (
    <div className="lg-view">
      <Brand to={to} />
      <header>
        <h1>{step?.setup ? "Set up your sign-in code." : "Enter your code."}</h1>
        <p>
          {step?.setup
            ? "Owners and Nexoro staff need a code from an authenticator app as well as a password."
            : "Open your authenticator app and type the 6-digit code for Nexoro."}
        </p>
      </header>
      {step?.setup ? (
        <div className="lg-setup">
          <ol>
            <li>Install an authenticator app, such as Google Authenticator.</li>
            <li>Delete any older Nexoro entry in your app first.</li>
            <li>
              Scan this picture with it. Scan it with a second device too, in case you lose one.
            </li>
            <li>Type the 6-digit code the app shows.</li>
          </ol>
          <Image
            src={step.setup.qr}
            alt="QR code for your authenticator app"
            width={176}
            height={176}
            unoptimized
          />
          <details>
            <summary>Cannot scan it?</summary>
            <p>Type this key into the app. Do not share it with anyone.</p>
            <code>{step.setup.key}</code>
          </details>
        </div>
      ) : null}
      {step ? (
        <form onSubmit={(e) => void submit(e)}>
          <Field
            label="6-digit code"
            required
            autoFocus
            inputMode="numeric"
            autoComplete="one-time-code"
            pattern="[0-9]{6}"
            title="The 6 digits in your authenticator app"
            maxLength={6}
            value={code}
            onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
          />
          {error ? <Note kind="error">{error}</Note> : null}
          <Submit busy={busy ? "Checking…" : null}>Continue</Submit>
        </form>
      ) : error ? (
        <Note kind="error">{error}</Note>
      ) : (
        <p role="status">One moment…</p>
      )}
      {step && !step.setup ? (
        <p className="lg-hint">
          Lost your phone? Contact {to === "studio" ? "your Nexoro administrator" : "Nexoro"}.
        </p>
      ) : null}
      <button type="button" className="lg-link lg-back" onClick={onBack}>
        Back to sign in
      </button>
    </div>
  );
}

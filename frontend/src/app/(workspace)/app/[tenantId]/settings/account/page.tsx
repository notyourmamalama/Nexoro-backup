"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";

import { BUTTON, MAIN_BUTTON } from "@/components/knowledge-form";
import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import { ApiError } from "@/lib/api/client";
import { renameMe } from "@/lib/api/people";
import {
  changePassword,
  ownEmail,
  sessionMinutes,
  signOutEverywhere,
  SignInError,
} from "@/lib/auth/session";

type Result = { ok: boolean; text: string } | null;

const FIELD = "w-full rounded-lg border border-(--line) bg-(--surface) px-3 py-2";
const MIN_LENGTH = 8; // as for an invitation

const problem = (e: unknown): Result => ({
  ok: false,
  text: e instanceof SignInError ? e.message : "Something went wrong. Please try again.",
});

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="flex max-w-md flex-col gap-3 text-sm">
      <h2 className="text-base font-medium">{title}</h2>
      {children}
    </section>
  );
}

const Said = ({ result }: { result: Result }) => (
  <p
    role={result && !result.ok ? "alert" : "status"}
    className={`empty:hidden ${result?.ok ? "text-(--muted)" : "text-red-700"}`}
  >
    {result?.text}
  </p>
);

export default function AccountPage() {
  const { tenantId, me } = useOffice();
  const role = me?.memberships.find((m) => m.tenant_id === tenantId)?.role;
  const [email, setEmail] = useState<string | null>(null);
  useEffect(() => {
    ownEmail().then(setEmail, () => {}); // only hides the address
  }, []);
  return (
    <main className="arrive mx-auto flex w-full max-w-3xl flex-1 flex-col gap-10 px-4 py-10">
      <div className="flex flex-col gap-1">
        <Link
          href={`/app/${tenantId}/settings`}
          className="text-sm text-(--muted) underline underline-offset-4"
        >
          Settings
        </Link>
        <h1 className="text-2xl font-semibold tracking-tight">My account</h1>
        {email ? <p className="text-sm break-all text-(--muted)">{email}</p> : null}
      </div>
      {me ? <NameForm key={me.user_id} myself={me.user_id} /> : null}
      <PasswordForm />
      {role === "owner" ? (
        <Section title="Two-step sign-in">
          <p>
            On. Owners sign in with their password and a 6-digit code from an authenticator app.
          </p>
          <p className="text-(--muted)">New phone or lost phone? Ask Nexoro to reset the code.</p>
        </Section>
      ) : null}
      <SignOut />
    </main>
  );
}

function NameForm({ myself }: { myself: string }) {
  const { tenantId, names, nameMe } = useOffice();
  const { explain } = useGuard();
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result>(null);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = String(new FormData(event.currentTarget).get("name") ?? "").trim();
    setBusy(true);
    setResult(null);
    try {
      await renameMe(tenantId, name);
      nameMe(name);
      setResult({ ok: true, text: "Name saved." });
    } catch (e) {
      const text =
        e instanceof ApiError && e.status === 422
          ? "Use 1 to 60 letters or digits, without hidden characters."
          : explain(e, "Could not save the name.");
      if (text !== null) setResult({ ok: false, text });
    } finally {
      setBusy(false);
    }
  }
  return (
    <Section title="Your name">
      <form onSubmit={(e) => void save(e)} className="flex flex-col gap-3">
        <label className="flex flex-col gap-1.5">
          <span className="text-(--muted)">
            Your colleagues see it on approvals and in history.
          </span>
          <input
            key={names[myself]}
            name="name"
            aria-label="Your name"
            required
            maxLength={60}
            autoComplete="name"
            defaultValue={names[myself] ?? ""}
            className={FIELD}
          />
        </label>
        <button type="submit" disabled={busy} className={`${MAIN_BUTTON} self-start`}>
          {busy ? "Saving…" : "Save name"}
        </button>
      </form>
      <Said result={result} />
    </Section>
  );
}

function PasswordForm() {
  const [shown, setShown] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result>(null);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    setBusy(true);
    setResult(null);
    try {
      await changePassword(String(data.get("current")), String(data.get("next")));
      form.reset();
      setResult({
        ok: true,
        text: `Password changed. Your other devices are signed out within ${sessionMinutes()} minutes.`,
      });
    } catch (e) {
      setResult(problem(e));
    } finally {
      setBusy(false);
    }
  }
  const type = shown ? "text" : "password";
  return (
    <Section title="Change password">
      <form onSubmit={(e) => void save(e)} className="flex flex-col gap-3">
        <label className="flex flex-col gap-1.5">
          Current password
          <input
            name="current"
            type={type}
            required
            autoComplete="current-password"
            className={FIELD}
          />
        </label>
        <label className="flex flex-col gap-1.5">
          New password, at least {MIN_LENGTH} characters
          <input
            name="next"
            type={type}
            required
            minLength={MIN_LENGTH}
            autoComplete="new-password"
            className={FIELD}
          />
        </label>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={shown} onChange={(e) => setShown(e.target.checked)} />
          Show passwords
        </label>
        <button type="submit" disabled={busy} className={`${MAIN_BUTTON} self-start`}>
          {busy ? "Changing…" : "Change password"}
        </button>
      </form>
      <Said result={result} />
    </Section>
  );
}

function SignOut() {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result>(null);

  async function leave() {
    setBusy(true);
    setResult(null);
    try {
      await signOutEverywhere();
    } catch (e) {
      setResult(problem(e));
      setBusy(false);
    }
  }
  return (
    <Section title="Sign out everywhere">
      <p className="text-(--muted)">
        Ends your sign-in on every device, this one too. Another device can keep working for up to{" "}
        {sessionMinutes()} minutes.
      </p>
      <button
        type="button"
        disabled={busy}
        onClick={() => void leave()}
        className={`${BUTTON} self-start`}
      >
        {busy ? "Signing out…" : "Sign out everywhere"}
      </button>
      <Said result={result} />
    </Section>
  );
}

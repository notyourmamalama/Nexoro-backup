"use client";

import Image from "next/image";
import { useState, type ComponentProps, type ReactNode } from "react";

/** Where each sign-in leads. This is wording and an address, never a permission. */
export const DESTINATIONS = {
  client: {
    home: "/app",
    signIn: "/login",
    badge: null,
    lead: "Your AI workforce is ready.",
    hint: "Enter your Nexoro workspace.",
    support: "Trouble signing in? Contact your workspace owner.",
  },
  studio: {
    home: "/studio",
    signIn: "/login/studio",
    badge: "Master Studio",
    lead: "Administrative access",
    hint: "For Nexoro staff only.",
    support: "Trouble signing in? Contact your Nexoro administrator.",
  },
} as const;
export type Destination = keyof typeof DESTINATIONS;

export function Brand({ to }: { to: Destination }) {
  const { badge } = DESTINATIONS[to];
  return (
    <div className="lg-brand">
      <Image src="/nexoro-fox.png" alt="Nexoro" width={132} height={119} priority />
      {badge ? <p className="lg-badge">{badge}</p> : null}
    </div>
  );
}

export function Field({ label, ...input }: { label: string } & ComponentProps<"input">) {
  return (
    <label className="lg-field">
      <span>{label}</span>
      <input {...input} />
    </label>
  );
}

export function PasswordField({
  label = "Password",
  ...input
}: { label?: string } & ComponentProps<"input">) {
  const [shown, setShown] = useState(false);
  return (
    <div className="lg-password">
      <Field label={label} required {...input} type={shown ? "text" : "password"} />
      <button
        type="button"
        aria-label="Show password"
        aria-pressed={shown}
        onClick={() => setShown(!shown)}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z" />
          <circle cx="12" cy="12" r="2.8" />
          <path className="lg-slash" d="M4.5 4.5l15 15" pathLength="1" />
        </svg>
      </button>
    </div>
  );
}

export function Submit({ busy, children }: { busy: string | null; children: ReactNode }) {
  return (
    <button type="submit" className="lg-submit" disabled={busy !== null}>
      {busy !== null ? <span className="lg-spinner" aria-hidden="true" /> : null}
      {busy ?? children}
    </button>
  );
}

export function Note({ kind, children }: { kind: "error" | "info"; children: ReactNode }) {
  return (
    <p role={kind === "error" ? "alert" : "status"} className="lg-note" data-kind={kind}>
      {children}
    </p>
  );
}

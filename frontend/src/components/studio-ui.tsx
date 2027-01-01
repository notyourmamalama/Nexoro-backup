"use client";

import { useLayoutEffect, useRef, useState, type FormEvent, type ReactNode } from "react";

import { serverSaid } from "../lib/api/studio-view";
import { useStudio } from "./studio-store";
import { useGuard } from "./use-guard";

/** Outline icons on a 24 unit grid. */
const ICONS: Record<string, string> = {
  grid: "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z",
  building: "M5 21V4h9v17M14 9h5v12M3 21h18M8 8h3M8 12h3M8 16h3",
  file: "M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6",
  mail: "M3 6h18v12H3zM3 7l9 6 9-6",
  users:
    "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM3 20c0-3.3 2.7-5.5 6-5.5s6 2.2 6 5.5M16 4.5a3.5 3.5 0 0 1 0 6M17.5 15c2.1.8 3.5 2.6 3.5 5",
  copy: "M8 8h12v12H8zM4 16V4h12",
  tool: "M14.5 6.5a4 4 0 0 1 5-1l-2.5 2.5 1.5 1.5L21 7a4 4 0 0 1-5.5 5L8 19.5a2 2 0 0 1-3-3l7.5-7a4 4 0 0 1 2-3z",
  pulse: "M3 12h4l3-8 4 16 3-8h4",
  plug: "M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4",
  server: "M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01",
  route:
    "M6 8a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM18 20a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM8 6h7a3 3 0 0 1 0 6H9a3 3 0 0 0 0 6h7",
  bars: "M5 20v-7M12 20V5M19 20v-10M3 20h18",
  folder: "M3 6h6l2 2h10v11H3z",
  key: "M8 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM12 12h9M17 12v4",
  list: "M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01",
  check: "M4 4h16v16H4zM8 12l3 3 5-6",
  stop: "M8.5 3h7L21 8.5v7L15.5 21h-7L3 15.5v-7zM12 8v5M12 16h.01",
  sliders: "M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4",
  shield: "M12 3l8 3v6c0 4.5-3.2 7.7-8 9-4.8-1.3-8-4.5-8-9V6zM9 12l2 2 4-4",
  menu: "M4 7h16M4 12h16M4 17h16",
  close: "M6 6l12 12M18 6L6 18",
  panel: "M4 4h16v16H4zM9 4v16",
  plus: "M12 5v14M5 12h14",
  refresh:
    "M20 11a8 8 0 0 0-14.5-4L4 8.5M4 4v4.5h4.5M4 13a8 8 0 0 0 14.5 4l1.5-1.5M20 20v-4.5h-4.5",
  out: "M10 4H5v16h5M15 8l4 4-4 4M19 12H9",
};

export function Icon({ name, size = 17 }: { name: string; size?: number }) {
  return (
    <svg
      aria-hidden="true"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={ICONS[name]} />
    </svg>
  );
}

export type Tone = "ok" | "live" | "warn" | "bad" | "none" | "idle";

/** A state as a dot and a word, never the colour alone. */
export function Pill({ tone, children }: { tone: Tone; children: ReactNode }) {
  return (
    <span className="st-pill" data-tone={tone}>
      {children}
    </span>
  );
}

export function PageHeader({
  title,
  children,
  actions,
}: {
  title: string;
  children?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
      <div className="min-w-0 max-w-[72ch]">
        <h1>{title}</h1>
        {children ? <p className="st-muted">{children}</p> : null}
      </div>
      {actions ? <div className="st-actions">{actions}</div> : null}
    </header>
  );
}

export function Panel({
  title,
  note,
  actions,
  flush,
  children,
}: {
  title: string;
  note?: ReactNode;
  actions?: ReactNode;
  /** the content brings its own padding (a table or a list) */
  flush?: boolean;
  children: ReactNode;
}) {
  return (
    <section className="st-panel">
      <header>
        <div className="min-w-0">
          <h2>{title}</h2>
          {note ? <p className="st-muted st-small">{note}</p> : null}
        </div>
        {actions ? <div className="st-actions">{actions}</div> : null}
      </header>
      {flush ? children : <div className="st-body">{children}</div>}
    </section>
  );
}

/** Says plainly that the backend does not provide something. Never a placeholder figure. */
export function Unavailable({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="st-body">
      <Pill tone="none">Not available</Pill>
      <p className="mt-2 font-medium">{title}</p>
      <div className="st-muted max-w-[68ch]">{children}</div>
    </div>
  );
}

export function Note({ tone, children }: { tone?: "ok" | "warn" | "bad"; children: ReactNode }) {
  return (
    <div className="st-note" data-tone={tone} role={tone === "bad" ? "alert" : "status"}>
      {children}
    </div>
  );
}

export function Skeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div role="status" className="st-body flex flex-col gap-3">
      <span className="sr-only">Loading…</span>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="st-skeleton" style={{ width: `${88 - i * 14}%` }} />
      ))}
    </div>
  );
}

/** The start of an id, with the whole of it on hover and one press to copy. */
export function Id({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      title={`${value} (press to copy)`}
      aria-label={`Copy id ${value}`}
      className="st-id cursor-pointer hover:underline"
      onClick={() =>
        void navigator.clipboard.writeText(value).then(
          () => {
            setCopied(true);
            setTimeout(() => setCopied(false), 1200);
          },
          () => {}, // clipboard refused: the whole id is still in the tooltip
        )
      }
    >
      {copied ? "Copied" : `${value.slice(0, 8)}…${value.slice(-4)}`}
    </button>
  );
}

/** A client by its name, with the short id beside it: two clients may have the same name. */
export function ClientName({ id }: { id: string }) {
  const name = useStudio().names[id];
  return name ? (
    <span className="inline-flex max-w-full flex-wrap items-baseline gap-x-2">
      <span className="min-w-0 font-medium break-words">{name}</span>
      <Id value={id} />
    </span>
  ) : (
    <Id value={id} />
  );
}

const TIME = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
export const when = (time: string | number) => TIME.format(new Date(time));
export const count = (n: number) => n.toLocaleString();

export type Column<T> = {
  label: string;
  end?: boolean;
  cell: (row: T) => ReactNode;
};

/** A table on wide screens; on a phone each row becomes a labelled block. */
export function DataTable<T>({
  caption,
  columns,
  rows,
  rowKey,
  empty,
}: {
  caption: string;
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T) => string;
  empty: ReactNode;
}) {
  if (rows.length === 0) return <p className="st-body st-muted">{empty}</p>;
  return (
    <div className="relative overflow-x-auto">
      <table className="st-table">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c.label} scope="col" data-end={c.end || undefined}>
                {c.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={rowKey(row)}>
              {columns.map((c) => (
                <td key={c.label} data-label={c.label} data-end={c.end || undefined}>
                  {c.cell(row)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The browser's own modal: it traps focus, closes on Escape and returns focus to where it was. */
export function Dialog({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  // a layout effect: its cleanup runs while the dialog is still in the page, so closing it gives focus back
  useLayoutEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);
  return (
    <dialog
      ref={ref}
      className="st-dialog"
      aria-label={title}
      onClose={(e) => {
        if (!e.currentTarget.open) onClose(); // a late event of a dialog that was opened again is not a close
      }}
    >
      <div className="flex items-center justify-between gap-4 px-5 pt-4">
        <h2 className="text-base font-semibold">{title}</h2>
        <button type="button" className="st-icon-btn" aria-label="Close" onClick={onClose}>
          <Icon name="close" />
        </button>
      </div>
      <div className="px-5 pt-2 pb-5">{children}</div>
    </dialog>
  );
}

export type Confirm = {
  title: string;
  /** what will happen, one line each */
  impact: string[];
  action: string;
  /** a word to type first, for what stops a client's work */
  word?: string;
};

function ConfirmDialog({
  confirm,
  onCancel,
  onConfirm,
}: {
  confirm: Confirm;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const [typed, setTyped] = useState("");
  const ready = !confirm.word || typed.trim().toUpperCase() === confirm.word;
  return (
    <Dialog title={confirm.title} onClose={onCancel}>
      <form
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (ready) onConfirm();
        }}
      >
        <ul className="st-note flex list-disc flex-col gap-1 pl-8">
          {confirm.impact.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
        <p className="st-muted st-small">
          The server records changes in the audit log under your account.
        </p>
        {confirm.word ? (
          <label className="st-field">
            Type {confirm.word} to confirm
            <input
              className="st-input"
              autoComplete="off"
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
            />
          </label>
        ) : null}
        <div className="st-actions justify-end">
          <button type="button" className="st-btn" onClick={onCancel}>
            Cancel
          </button>
          <button
            type="submit"
            className="st-btn"
            data-kind={confirm.word ? "danger" : "primary"}
            disabled={!ready}
          >
            {confirm.action}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

export type FormValues = {
  text: (name: string) => string;
  on: (name: string) => boolean;
  /** the value of the button that was pressed */
  button: string;
};
/** What a form is about to do: a request already checked here, and what to confirm first. */
export type Prepared = {
  run: () => Promise<string>;
  confirm?: Confirm;
  /** the workspace it changes, for this session's list of actions */
  tenant?: string;
};

/** Unwraps a request builder's answer: a string is the reason the form cannot be sent. */
export function must<T extends object>(request: T | string): T {
  if (typeof request === "string") throw new Error(request);
  return request;
}

/** Every staff action goes through here: check, confirm when it matters, send once, then say what the server
 * answered. Nothing is shown as done before the server says so. */
export function ActionForm({
  prepare,
  buttons,
  children,
  onDone,
}: {
  prepare: (values: FormValues) => Prepared;
  buttons: { label: string; value?: string; kind?: "primary" | "danger" }[];
  children?: ReactNode;
  onDone?: () => void;
}) {
  const { explain } = useGuard();
  const { log } = useStudio();
  const form = useRef<HTMLFormElement>(null);
  const [asking, setAsking] = useState<Prepared | null>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ tone: "ok" | "bad"; text: string } | null>(null);

  const failed = (error: unknown) => {
    const text = serverSaid(error) ?? explain(error, "The request could not be completed.");
    setResult(text === null ? null : { tone: "bad", text });
  };

  async function send(prepared: Prepared) {
    setAsking(null);
    setBusy(true);
    try {
      const text = await prepared.run();
      setResult({ tone: "ok", text });
      log(text, prepared.tenant ?? null);
      form.current?.reset(); // no typed key or reason stays in the page
      onDone?.();
    } catch (error) {
      failed(error);
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    const pressed = (event.nativeEvent as SubmitEvent).submitter;
    setResult(null);
    try {
      const prepared = prepare({
        text: (name) => String(data.get(name) ?? ""),
        on: (name) => data.get(name) === "on",
        button: pressed?.getAttribute("value") ?? "",
      });
      if (prepared.confirm) setAsking(prepared);
      else void send(prepared);
    } catch (error) {
      failed(error);
    }
  }

  return (
    <>
      <form ref={form} className="st-form" autoComplete="off" onSubmit={submit}>
        {children}
        <div className="st-wide st-actions">
          {buttons.map((b) => (
            <button
              key={b.label}
              type="submit"
              value={b.value}
              className="st-btn"
              data-kind={b.kind}
              disabled={busy}
            >
              {busy && buttons.length === 1 ? "Sending…" : b.label}
            </button>
          ))}
        </div>
        {result ? (
          <div className="st-wide">
            <Note tone={result.tone}>{result.text}</Note>
          </div>
        ) : null}
      </form>
      {asking?.confirm ? (
        <ConfirmDialog
          confirm={asking.confirm}
          onCancel={() => setAsking(null)}
          onConfirm={() => void send(asking)}
        />
      ) : null}
    </>
  );
}

export function Field({
  label,
  hint,
  wide,
  children,
}: {
  label: string;
  hint?: string;
  wide?: boolean;
  children: ReactNode;
}) {
  return (
    <label className={wide ? "st-field st-wide" : "st-field"}>
      {label}
      {children}
      {hint ? <small>{hint}</small> : null}
    </label>
  );
}

export function TierSelect() {
  return (
    <Field label="Tier" hint="Chooses the model route set in the backend.">
      <select name="tier" defaultValue="worker" className="st-input">
        <option value="nano">nano</option>
        <option value="worker">worker</option>
        <option value="boss">boss</option>
      </select>
    </Field>
  );
}

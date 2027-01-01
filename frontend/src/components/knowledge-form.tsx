"use client";

import { useState, type FormEvent } from "react";

import { MAX_TEXT, type Text } from "@/lib/api/knowledge";

export const BUTTON =
  "cursor-pointer rounded-xl border border-(--line) px-4 py-2 text-sm transition-colors hover:bg-neutral-100 disabled:cursor-default disabled:opacity-60";
export const MAIN_BUTTON =
  "cursor-pointer rounded-xl bg-(--accent) px-4 py-2 text-sm font-medium text-white disabled:cursor-default disabled:opacity-60";

/** A viewer may not read what the company told its agents. */
export function AskAnOwner() {
  return (
    <p className="text-sm text-(--muted)">
      Your role can only view this workspace. Ask an owner to open or change company knowledge.
    </p>
  );
}

/** Title and text. `onSave` answers with what went wrong, or null; nothing typed is lost by a failure. */
export function KnowledgeForm({
  start,
  onSave,
  onCancel,
}: {
  start?: Text;
  onSave: (text: Text) => Promise<string | null>;
  onCancel: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const title = String(form.get("title") ?? "").trim();
    const text = String(form.get("text") ?? "").replaceAll("\r\n", "\n");
    if (!title || !text.trim()) return setError("Write a title and a text.");
    setBusy(true);
    setError(null);
    setError(await onSave({ title, text }));
    setBusy(false);
  }
  const field = "rounded-lg border border-(--line) bg-(--surface) px-3 py-2";
  return (
    <form onSubmit={(e) => void save(e)} className="flex flex-col gap-3 text-sm">
      <label className="flex flex-col gap-1.5">
        Title
        <input
          name="title"
          required
          maxLength={200}
          autoFocus
          defaultValue={start?.title}
          placeholder="Price list 2027"
          className={field}
        />
      </label>
      <label className="flex flex-col gap-1.5">
        Text
        <textarea
          name="text"
          required
          maxLength={MAX_TEXT}
          rows={12}
          defaultValue={start?.text}
          placeholder={"Haircut: 40 EUR\nOpening hours: Monday to Friday, 9 to 18"}
          aria-describedby="knowledge-hint"
          className={`${field} min-h-40 leading-6`}
        />
      </label>
      <p id="knowledge-hint" className="text-xs text-(--muted)">
        Write it or paste it from Word, Excel or a web page. Facts are found in lines like “Haircut:
        40 EUR” and in pasted tables. Do not add passwords or card numbers.
      </p>
      {error ? (
        <p role="alert" className="text-red-700">
          {error}
        </p>
      ) : null}
      <div className="flex gap-2">
        <button type="submit" disabled={busy} className={MAIN_BUTTON}>
          {busy ? "Saving…" : "Save"}
        </button>
        <button type="button" disabled={busy} onClick={onCancel} className={BUTTON}>
          Cancel
        </button>
      </div>
    </form>
  );
}

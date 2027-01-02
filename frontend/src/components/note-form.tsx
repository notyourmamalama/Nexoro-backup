"use client";

import { useId, useState, type FormEvent } from "react";

import { BUTTON, MAIN_BUTTON } from "@/components/knowledge-form";
import { MAX_NOTE } from "@/lib/api/notes";

/** One fact. `onSave` answers with what went wrong, or null; nothing typed is lost by a failure. */
export function NoteForm({
  start,
  onSave,
  onCancel,
}: {
  start?: string;
  onSave: (text: string) => Promise<string | null>;
  onCancel: () => void;
}) {
  const hint = useId();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = String(new FormData(event.currentTarget).get("note") ?? "")
      .replaceAll("\r\n", "\n")
      .trim();
    if (!text || text.length > MAX_NOTE) return setError(`Use 1 to ${MAX_NOTE} characters.`);
    setBusy(true);
    setError(null);
    setError(await onSave(text));
    setBusy(false);
  }
  return (
    <form onSubmit={(e) => void save(e)} className="flex flex-col gap-3 text-sm">
      <label className="flex flex-col gap-1.5">
        {start === undefined ? "New note" : "Correct the note"}
        <textarea
          name="note"
          required
          autoFocus
          rows={3}
          maxLength={Math.max(MAX_NOTE, start?.length ?? 0)}
          defaultValue={start}
          placeholder="We are closed on 24 December."
          aria-describedby={hint}
          className="rounded-lg border border-(--line) bg-(--surface) px-3 py-2 leading-6"
        />
      </label>
      <p id={hint} className="text-xs text-(--muted)">
        Write one fact. An agent gets it when a question has a word in common with it, so a rule
        such as “always answer in German” does not belong here but in the agent’s instructions. Do
        not add passwords or card numbers.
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

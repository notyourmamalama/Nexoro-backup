"use client";

import Link from "next/link";
import { useState } from "react";

import { NoteForm } from "@/components/note-form";
import { useGuard } from "@/components/use-guard";
import {
  correctNote,
  deleteNote,
  noteDocument,
  noteOrigin,
  stopNote,
  type Note,
} from "@/lib/api/notes";

const SMALL =
  "min-h-9 cursor-pointer text-xs whitespace-nowrap underline underline-offset-4 disabled:cursor-default disabled:opacity-60";

/** One note: what it says, where it came from, and what this person may do with it. */
export function NoteRow({
  tenantId,
  note,
  documents,
  owner,
  onCorrected,
  onStopped,
  onDeleted,
}: {
  tenantId: string;
  note: Note;
  documents: Map<string, string>;
  owner: boolean;
  onCorrected: (note: Note) => void;
  onStopped: () => void;
  onDeleted: () => void;
}) {
  const { explain } = useGuard();
  const [doing, setDoing] = useState<"correct" | "delete" | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const source = noteDocument(note);
  const stopped = note.status === "archived";

  async function run(work: () => Promise<void>, fallback: string) {
    setBusy(true);
    setProblem(null);
    try {
      await work();
    } catch (e) {
      setProblem(explain(e, fallback));
      setBusy(false); // after a success this row is gone
    }
  }
  if (doing === "correct")
    return (
      <li className="py-3">
        <NoteForm
          start={note.content}
          onCancel={() => setDoing(null)}
          onSave={async (text) => {
            if (text === note.content) {
              setDoing(null);
              return null;
            }
            try {
              onCorrected(await correctNote(tenantId, note, text));
              return null;
            } catch (e) {
              return explain(e, "Could not save the note.");
            }
          }}
        />
      </li>
    );
  return (
    <li className="flex flex-col gap-1 py-3 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1">
        <p className="min-w-0 flex-1 basis-64 wrap-anywhere whitespace-pre-line">{note.content}</p>
        {doing === null ? (
          <div className="flex gap-4">
            {stopped ? (
              owner && !source ? ( // the confirmed fact of a document keeps its note
                <button
                  type="button"
                  onClick={() => setDoing("delete")}
                  className={`${SMALL} text-red-700`}
                >
                  Delete<span className="sr-only">: {note.content}</span>
                </button>
              ) : null
            ) : (
              <>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setDoing("correct")}
                  className={SMALL}
                >
                  Correct<span className="sr-only">: {note.content}</span>
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      await stopNote(tenantId, note.id);
                      onStopped();
                    }, "Could not stop the note.")
                  }
                  className={`${SMALL} text-(--muted)`}
                >
                  Stop using<span className="sr-only">: {note.content}</span>
                </button>
              </>
            )}
          </div>
        ) : null}
      </div>
      <p className="text-xs wrap-anywhere text-(--muted)">
        {source ? (
          <>
            From{" "}
            <Link
              href={`/app/${tenantId}/knowledge/${source}`}
              className="underline underline-offset-4"
            >
              {documents.get(source) ?? "a document"}
            </Link>
          </>
        ) : (
          noteOrigin(note)
        )}
        {note.subject_ref ? ` · about ${note.subject_ref}` : ""} ·{" "}
        {new Date(note.created_at).toLocaleDateString()}
        {stopped && note.archived_at
          ? ` · ${note.archived_reason === "superseded" ? "corrected" : "stopped"} ${new Date(note.archived_at).toLocaleDateString()}`
          : ""}
      </p>
      {doing === "delete" ? (
        <div className="flex flex-wrap items-center gap-4">
          <p role="status" className="basis-full">
            Delete this note for good? It cannot be brought back.
          </p>
          <button
            type="button"
            disabled={busy}
            onClick={() =>
              void run(async () => {
                await deleteNote(tenantId, note.id);
                onDeleted();
              }, "Could not delete the note.")
            }
            className={`${SMALL} text-red-700`}
          >
            {busy ? "Deleting…" : "Yes, delete it"}
          </button>
          <button
            type="button"
            autoFocus
            disabled={busy}
            onClick={() => {
              setDoing(null);
              setProblem(null);
            }}
            className={SMALL}
          >
            Keep it
          </button>
        </div>
      ) : null}
      {problem ? (
        <p role="alert" className="text-red-700">
          {problem}
        </p>
      ) : null}
    </li>
  );
}

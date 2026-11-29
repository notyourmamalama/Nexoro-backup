"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, SignedOutError } from "@/lib/api/client";
import {
  draftLabel,
  draftState,
  formatSize,
  isFinal,
  MAX_FILES,
  removalMessage,
  type Draft,
  type FileInfo,
} from "@/lib/api/files";
import { downloadFile, getFile, removeFile, uploadFile } from "@/lib/api/nexoro";

const POLL_MS = 1000;
const TONE = {
  working: "border-amber-400",
  ready: "border-emerald-500",
  partial: "border-amber-500 border-dashed",
  problem: "border-red-500",
} as const;

/**
 * The files being prepared for the next message. Each is uploaded at once, then its status is
 * followed until the server says it is ready, failed or unsupported. Nothing is sent from here.
 */
export function useDrafts(tenantId: string, conversationId: string, onSignedOut: () => void) {
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const latest = useRef<Draft[]>([]); // the same list, readable synchronously (limits, retries)
  const signedOut = useRef(onSignedOut);
  useEffect(() => {
    signedOut.current = onSignedOut;
  });

  const apply = useCallback((next: Draft[]) => {
    latest.current = next;
    setDrafts(next);
  }, []);

  const patch = useCallback(
    (key: string, change: Partial<Draft>) => {
      apply(latest.current.map((d) => (d.key === key ? { ...d, ...change } : d)));
    },
    [apply],
  );

  const follow = useCallback(
    async (key: string, id: string) => {
      for (;;) {
        await new Promise((r) => setTimeout(r, POLL_MS));
        try {
          const file = await getFile(tenantId, id);
          patch(key, { file });
          if (isFinal(file.status)) return;
        } catch (e) {
          if (e instanceof SignedOutError) return signedOut.current();
          patch(key, { error: "Lost contact with the server; remove the file and try again." });
          return;
        }
      }
    },
    [tenantId, patch],
  );

  const add = useCallback(
    async (files: FileList | File[]) => {
      for (const file of Array.from(files)) {
        if (latest.current.length >= MAX_FILES) return;
        const key = crypto.randomUUID();
        apply([
          ...latest.current,
          { key, name: file.name, size: file.size, file: null, error: null, notice: null },
        ]);
        try {
          const info = await uploadFile(tenantId, conversationId, file);
          patch(key, { file: info });
          if (!isFinal(info.status)) void follow(key, info.id);
        } catch (e) {
          if (e instanceof SignedOutError) return signedOut.current();
          patch(key, { error: e instanceof Error ? e.message : "The upload failed." });
        }
      }
    },
    [tenantId, conversationId, apply, patch, follow],
  );

  /** Drop a file from the message. One the server already stored is removed there too; if the
   * server refuses, the chip stays and says why, so nothing is hidden that still exists. */
  const remove = useCallback(
    async (key: string) => {
      const draft = latest.current.find((d) => d.key === key);
      if (!draft) return;
      const drop = () => apply(latest.current.filter((d) => d.key !== key));
      if (!draft.file) return drop(); // nothing was stored
      try {
        await removeFile(tenantId, draft.file.id);
        drop();
      } catch (e) {
        if (e instanceof SignedOutError) return signedOut.current();
        if (e instanceof ApiError && e.status === 404) return drop(); // already gone
        patch(key, { notice: removalMessage(e instanceof ApiError ? e.status : 0) });
      }
    },
    [tenantId, apply, patch],
  );
  const clear = useCallback(() => apply([]), [apply]);
  return { drafts, add, remove, clear };
}

/** A file waiting to be sent: name, size and what is happening to it. */
export function DraftChip({
  draft,
  onRemove,
}: {
  draft: Draft;
  onRemove: () => void | Promise<void>;
}) {
  const state = draftState(draft);
  return (
    <li
      data-file-state={state}
      className={`flex items-center gap-2 rounded-md border px-2 py-1 text-xs ${TONE[state]}`}
    >
      <span className="min-w-0">
        <span className="block truncate font-medium">{draft.name}</span>
        <span className="block text-neutral-600 dark:text-neutral-400">
          {formatSize(draft.size)} · {draftLabel(draft)}
        </span>
        {draft.notice ? (
          <span role="alert" className="block text-red-700 dark:text-red-400">
            {draft.notice}
          </span>
        ) : null}
      </span>
      <button
        type="button"
        onClick={onRemove}
        aria-label={`Remove ${draft.name}`}
        className="px-1 text-base leading-none"
      >
        ×
      </button>
    </li>
  );
}

/** A file that belongs to a message: the customer's upload, or a report the Lead generated. */
export function FileCard({ file, tenantId }: { file: FileInfo; tenantId: string }) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [removed, setRemoved] = useState(file.status === "removed");
  const generated = file.direction === "generated";

  async function remove() {
    setBusy(true);
    setError(null);
    try {
      await removeFile(tenantId, file.id);
      setRemoved(true);
    } catch (e) {
      setError(removalMessage(e instanceof ApiError ? e.status : 0));
    } finally {
      setBusy(false);
    }
  }

  async function download() {
    setBusy(true);
    setError(null);
    try {
      const blob = await downloadFile(tenantId, file.id);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = file.filename;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (e) {
      setError(e instanceof Error ? `Download failed: ${e.message}` : "Download failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      data-file-card={file.direction}
      className="flex max-w-[85%] flex-col gap-1 rounded-lg border border-neutral-300 px-3 py-2 text-sm dark:border-neutral-700"
    >
      <p className="text-xs uppercase tracking-wide text-neutral-500">
        {generated ? "Generated report" : "Uploaded document"}
      </p>
      <p className="break-all font-medium">{file.filename}</p>
      <p className="text-xs text-neutral-600 dark:text-neutral-400">
        {formatSize(file.size_bytes)} · PDF/text
      </p>
      {file.status === "partial" && !removed ? (
        <p role="note" className="text-xs text-amber-700 dark:text-amber-400">
          Partly readable: {file.status_text ?? "only part of this file could be read."}
        </p>
      ) : null}
      {removed ? (
        <p className="text-xs text-neutral-600 dark:text-neutral-400">
          Removed. It is no longer stored or downloadable.
        </p>
      ) : (
        <div className="flex gap-2">
          <button
            type="button"
            onClick={download}
            disabled={busy}
            className="rounded-md border border-neutral-400 px-3 py-1 text-xs disabled:opacity-50"
          >
            {busy ? "Working…" : "Download"}
          </button>
          <button
            type="button"
            onClick={remove}
            disabled={busy}
            className="rounded-md border border-neutral-400 px-3 py-1 text-xs disabled:opacity-50"
          >
            Remove
          </button>
        </div>
      )}
      {error ? (
        <p role="alert" className="text-xs text-red-700 dark:text-red-400">
          {error}
        </p>
      ) : null}
    </div>
  );
}

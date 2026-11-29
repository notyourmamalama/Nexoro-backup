/** Files in a conversation: what the API returns, and the small rules the composer applies to them. */

export type FileStatus =
  | "uploaded"
  | "validating"
  | "processing"
  | "ready"
  | "partial"
  | "failed"
  | "unsupported"
  | "removed";

export type FileInfo = {
  id: string;
  conversation_id: string;
  message_id: string | null;
  task_id: string | null;
  direction: "inbound" | "generated";
  filename: string;
  mime_type: string;
  size_bytes: number;
  status: FileStatus;
  error_code: string | null;
  status_text: string | null;
  created_at: string;
};

/** One file in the composer before it is sent: still uploading, or known to the server. */
export type Draft = {
  key: string;
  name: string;
  size: number;
  file: FileInfo | null; // null until the upload has returned
  error: string | null; // an upload refused or lost; the server never saw a usable file
  notice: string | null; // something to tell the customer that does not block sending (a refused removal)
};

export const ACCEPT = ".pdf,.txt,application/pdf,text/plain";
export const MAX_FILES = 5;

export function isFinal(status: FileStatus): boolean {
  return (
    status === "ready" ||
    status === "partial" ||
    status === "failed" ||
    status === "unsupported" ||
    status === "removed"
  );
}

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10 * 1024 ? 1 : 0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** What a chip says about a draft. */
export function draftLabel(d: Draft): string {
  if (d.error) return d.error;
  if (!d.file) return "Uploading…";
  switch (d.file.status) {
    case "uploaded":
    case "validating":
    case "processing":
      return "Processing…";
    case "ready":
      return "Ready";
    case "partial":
      return `Partly readable: ${d.file.status_text ?? "only part of this file could be read."}`;
    case "removed":
      return "Removed";
    case "failed":
    case "unsupported":
      return d.file.status_text ?? "This file could not be read.";
  }
}

/** `partial` is usable but known to be incomplete: it is sent with its warning, never shown as ready. */
export type DraftState = "working" | "ready" | "partial" | "problem";

export function draftState(d: Draft): DraftState {
  if (d.error) return "problem";
  if (!d.file) return "working";
  if (d.file.status === "ready") return "ready";
  if (d.file.status === "partial") return "partial";
  return isFinal(d.file.status) ? "problem" : "working";
}

/** Send is allowed when every attachment is ready or partly readable: a failed or unfinished file is never sent. */
export function canSend(text: string, drafts: Draft[]): boolean {
  return (
    text.trim().length > 0 && drafts.every((d) => ["ready", "partial"].includes(draftState(d)))
  );
}

/** What the customer is told when the server refuses to remove a file. */
export function removalMessage(status: number): string {
  switch (status) {
    case 403:
      return "Only the workspace owner or whoever uploaded this file can remove it.";
    case 409:
      return "This file is still being processed or used by a running task. Try again in a moment.";
    case 503:
      return "The file could not be deleted yet. Please try again.";
    default:
      return "The file could not be removed. Please try again.";
  }
}

export function readyIds(drafts: Draft[]): string[] {
  return drafts.flatMap((d) =>
    d.file && (d.file.status === "ready" || d.file.status === "partial") ? [d.file.id] : [],
  );
}

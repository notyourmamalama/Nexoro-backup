import { describe, expect, it } from "vitest";

import {
  canSend,
  draftLabel,
  draftState,
  formatSize,
  readyIds,
  removalMessage,
  type Draft,
  type FileInfo,
} from "./files";

function info(status: FileInfo["status"], over: Partial<FileInfo> = {}): FileInfo {
  return {
    id: "f1",
    conversation_id: "c",
    message_id: null,
    task_id: null,
    direction: "inbound",
    filename: "a.pdf",
    mime_type: "application/pdf",
    size_bytes: 10,
    status,
    error_code: null,
    status_text: null,
    created_at: "",
    ...over,
  };
}
const draft = (file: FileInfo | null, error: string | null = null): Draft => ({
  key: "k",
  name: "a.pdf",
  size: 10,
  file,
  error,
  notice: null,
});

describe("attachments in the composer", () => {
  it("shows uploading, processing and ready honestly", () => {
    expect(draftLabel(draft(null))).toBe("Uploading…");
    expect(draftLabel(draft(info("uploaded")))).toBe("Processing…");
    expect(draftLabel(draft(info("processing")))).toBe("Processing…");
    expect(draftLabel(draft(info("ready")))).toBe("Ready");
  });

  it("shows why a file failed or is unsupported, and the upload error when it never arrived", () => {
    const scanned = info("unsupported", { status_text: "This PDF has no extractable text." });
    expect(draftLabel(draft(scanned))).toBe("This PDF has no extractable text.");
    expect(draftState(draft(scanned))).toBe("problem");
    expect(draftLabel(draft(null, "That file is too large."))).toBe("That file is too large.");
  });

  it("allows Send only when text exists and every attachment is ready", () => {
    expect(canSend("hello", [])).toBe(true);
    expect(canSend("  ", [])).toBe(false);
    expect(canSend("hello", [draft(info("ready"))])).toBe(true);
    expect(canSend("hello", [draft(info("ready")), draft(info("processing"))])).toBe(false);
    expect(canSend("hello", [draft(info("failed"))])).toBe(false);
    expect(canSend("hello", [draft(null)])).toBe(false);
    expect(canSend("hello", [draft(null, "upload failed")])).toBe(false);
  });

  it("sends only ready files", () => {
    expect(
      readyIds([draft(info("ready", { id: "a" })), draft(info("failed", { id: "b" }))]),
    ).toEqual(["a"]);
  });

  it("formats sizes", () => {
    expect(formatSize(512)).toBe("512 B");
    expect(formatSize(2048)).toBe("2.0 KB");
    expect(formatSize(5 * 1024 * 1024)).toBe("5.0 MB");
  });

  it("treats a removed file as final and never sendable", () => {
    expect(draftLabel(draft(info("removed")))).toBe("Removed");
    expect(draftState(draft(info("removed")))).toBe("problem");
    expect(canSend("hello", [draft(info("removed"))])).toBe(false);
  });

  it("explains each refused removal honestly", () => {
    expect(removalMessage(403)).toMatch(/owner or whoever uploaded/);
    expect(removalMessage(409)).toMatch(/still being processed or used/);
    expect(removalMessage(503)).toMatch(/could not be deleted yet/);
    expect(removalMessage(0)).toMatch(/could not be removed/);
  });

  it("shows a partly readable file with its reason, sends it, and never calls it ready", () => {
    const partial = info("partial", { status_text: "This PDF is damaged and had to be repaired." });
    expect(draftLabel(draft(partial))).toBe(
      "Partly readable: This PDF is damaged and had to be repaired.",
    );
    expect(draftState(draft(partial))).toBe("partial");
    expect(canSend("hello", [draft(partial), draft(info("ready"))])).toBe(true);
    expect(canSend("hello", [draft(partial), draft(info("failed"))])).toBe(false);
    expect(
      readyIds([draft(info("partial", { id: "p" })), draft(info("failed", { id: "f" }))]),
    ).toEqual(["p"]);
  });
});

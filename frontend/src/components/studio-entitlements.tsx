"use client";

import { useState, type FormEvent } from "react";

import { newEntitlements, setEntitlements } from "../lib/api/studio";
import { useGuard } from "./use-guard";

const FIELD = "rounded-md border border-neutral-300 px-2 py-1 dark:border-neutral-700";

/** Staff set a client's features and limits: whether it may make mailboxes, and how many active agents it may have.
 * The whole set is saved each time. The server enforces it on the client's own requests and audits each change. */
export function StudioEntitlements() {
  const { explain } = useGuard();
  const [done, setDone] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function submit(form: FormEvent<HTMLFormElement>) {
    form.preventDefault();
    const data = new FormData(form.currentTarget);
    const text = (name: string) => String(data.get(name) ?? "");
    const request = newEntitlements(text("client"), data.get("mailboxes") === "on", text("max"));
    setDone(null);
    if (typeof request === "string") return setProblem(request);
    try {
      setProblem(null);
      await setEntitlements(request);
      setDone("Features and limits saved.");
    } catch (error) {
      setProblem(explain(error, "Could not save the client's features and limits.") ?? null);
    }
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3">
      <h2 className="text-lg font-medium">Client features and limits</h2>
      <label className="flex flex-col gap-1 text-sm">
        Client id
        <input name="client" required className={FIELD} />
      </label>
      <label className="flex items-center gap-2 text-sm">
        <input name="mailboxes" type="checkbox" defaultChecked />
        The client may make mailboxes
      </label>
      <label className="flex flex-col gap-1 text-sm">
        Most active agents (empty for no limit)
        <input name="max" inputMode="numeric" className={FIELD} />
      </label>
      <button
        type="submit"
        className="w-fit rounded-md border border-neutral-300 px-3 py-1 text-sm dark:border-neutral-700"
      >
        Save features and limits
      </button>
      {problem && (
        <p role="alert" className="text-red-700">
          {problem}
        </p>
      )}
      {done && <p role="status">{done}</p>}
    </form>
  );
}

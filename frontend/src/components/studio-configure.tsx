"use client";

import { useState, type FormEvent } from "react";

import { newVersion, publishVersion } from "../lib/api/studio";
import { useGuard } from "./use-guard";

const FIELD = "rounded-md border border-neutral-300 px-2 py-1 dark:border-neutral-700";

/** Staff edit one agent: new instructions and tier are published as its next version (the old ones stay), and its
 * token limit can be set or cleared. New tasks use the new version. The server audits the change. */
export function StudioConfigure() {
  const { explain } = useGuard();
  const [made, setMade] = useState<number | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function submit(form: FormEvent<HTMLFormElement>) {
    form.preventDefault();
    const data = new FormData(form.currentTarget);
    const text = (name: string) => String(data.get(name) ?? "");
    const request = newVersion(
      text("client"),
      text("agent"),
      text("instructions"),
      text("tier"),
      text("limit"),
      data.get("clear") === "on",
    );
    setMade(null);
    if (typeof request === "string") return setProblem(request);
    try {
      setProblem(null);
      setMade((await publishVersion(request)).version);
    } catch (error) {
      setProblem(explain(error, "Could not publish the version.") ?? null);
    }
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3">
      <h2 className="text-lg font-medium">Publish a new agent version</h2>
      <label className="flex flex-col gap-1 text-sm">
        Client id
        <input name="client" required className={FIELD} />
      </label>
      <label className="flex flex-col gap-1 text-sm">
        Agent id
        <input name="agent" required className={FIELD} />
      </label>
      <label className="flex flex-col gap-1 text-sm">
        Instructions
        <textarea name="instructions" required maxLength={8000} rows={4} className={FIELD} />
      </label>
      <label className="flex flex-col gap-1 text-sm">
        Tier
        <select name="tier" defaultValue="worker" className={FIELD}>
          <option value="nano">nano</option>
          <option value="worker">worker</option>
          <option value="boss">boss</option>
        </select>
      </label>
      <label className="flex flex-col gap-1 text-sm">
        Token limit for this agent (empty keeps the current one)
        <input name="limit" inputMode="numeric" className={FIELD} />
      </label>
      <label className="flex items-center gap-2 text-sm">
        <input name="clear" type="checkbox" />
        Remove the agent&apos;s token limit
      </label>
      <button
        type="submit"
        className="w-fit rounded-md border border-neutral-300 px-3 py-1 text-sm dark:border-neutral-700"
      >
        Publish version
      </button>
      {problem && (
        <p role="alert" className="text-red-700">
          {problem}
        </p>
      )}
      {made !== null && <p role="status">Version {made} published. New tasks use it.</p>}
    </form>
  );
}

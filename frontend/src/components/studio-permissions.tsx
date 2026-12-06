"use client";

import { useState, type FormEvent } from "react";

import { accessChange, sendAccess } from "../lib/api/studio";
import { useGuard } from "./use-guard";

const FIELD = "rounded-md border border-neutral-300 px-2 py-1 dark:border-neutral-700";

/** Staff choose which of a client's agents may use a mailbox (and whether it may send from it) or a connection. A
 * connection with no grant is refused at the agent's next call. Sending still needs a person's approval of each
 * message, which this form cannot turn off. The server audits each change. */
export function StudioPermissions() {
  const { explain } = useGuard();
  const [done, setDone] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function submit(form: FormEvent<HTMLFormElement>) {
    form.preventDefault();
    const remove = (form.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "remove";
    const data = new FormData(form.currentTarget);
    const text = (name: string) => String(data.get(name) ?? "");
    const request = accessChange(
      text("client"),
      text("what"),
      text("target"),
      text("agent"),
      remove,
      data.get("send") === "on",
    );
    setDone(null);
    if (typeof request === "string") return setProblem(request);
    try {
      setProblem(null);
      await sendAccess(request);
      setDone(remove ? "Access removed." : "Access saved.");
    } catch (error) {
      setProblem(explain(error, "Could not change the agent's access.") ?? null);
    }
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3">
      <h2 className="text-lg font-medium">Agent access to a mailbox or connection</h2>
      <label className="flex flex-col gap-1 text-sm">
        Client id
        <input name="client" required className={FIELD} />
      </label>
      <label className="flex flex-col gap-1 text-sm">
        What
        <select name="what" defaultValue="mailbox" className={FIELD}>
          <option value="mailbox">mailbox</option>
          <option value="connection">connection</option>
        </select>
      </label>
      <label className="flex flex-col gap-1 text-sm">
        Mailbox or connection id
        <input name="target" required className={FIELD} />
      </label>
      <label className="flex flex-col gap-1 text-sm">
        Agent id
        <input name="agent" required className={FIELD} />
      </label>
      <label className="flex items-center gap-2 text-sm">
        <input name="send" type="checkbox" />
        Mailbox only: allow the agent to propose sending (a person still approves each message)
      </label>
      <div className="flex gap-2">
        <button
          type="submit"
          value="save"
          className="w-fit rounded-md border border-neutral-300 px-3 py-1 text-sm dark:border-neutral-700"
        >
          Save access
        </button>
        <button
          type="submit"
          value="remove"
          className="w-fit rounded-md border border-neutral-300 px-3 py-1 text-sm dark:border-neutral-700"
        >
          Remove access
        </button>
      </div>
      {problem && (
        <p role="alert" className="text-red-700">
          {problem}
        </p>
      )}
      {done && <p role="status">{done}</p>}
    </form>
  );
}

"use client";

import { useState, type FormEvent } from "react";

import { connectClient, newConnection, newMailbox, provisionMailbox } from "../lib/api/studio";
import { useGuard } from "./use-guard";

const FIELD = "rounded-md border border-neutral-300 px-2 py-1 dark:border-neutral-700";
const BUTTON =
  "w-fit rounded-md border border-neutral-300 px-3 py-1 text-sm dark:border-neutral-700";

/** Staff connect a client's mailbox provider with its API key, then create mailboxes on that connection. The key is
 * sent once, sealed by the server for that client and never shown again; the form is cleared after sending. */
export function StudioIntegrations() {
  const { explain } = useGuard();
  const [connected, setConnected] = useState<string | null>(null);
  const [mailbox, setMailbox] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function connect(form: FormEvent<HTMLFormElement>) {
    form.preventDefault();
    const element = form.currentTarget;
    const data = new FormData(element);
    const text = (name: string) => String(data.get(name) ?? "");
    const request = newConnection(text("client"), text("connector"), text("label"), text("key"));
    setConnected(null);
    if (typeof request === "string") return setProblem(request);
    try {
      setProblem(null);
      setConnected((await connectClient(request)).connection_id);
      element.reset(); // the key does not stay in the page
    } catch (error) {
      setProblem(explain(error, "Could not connect the account.") ?? null);
    }
  }

  async function provision(form: FormEvent<HTMLFormElement>) {
    form.preventDefault();
    const data = new FormData(form.currentTarget);
    const text = (name: string) => String(data.get(name) ?? "");
    const request = newMailbox(
      text("client"),
      text("connection"),
      text("username"),
      text("display"),
      text("agent"),
      data.get("send") === "on",
    );
    setMailbox(null);
    if (typeof request === "string") return setProblem(request);
    try {
      setProblem(null);
      setMailbox((await provisionMailbox(request)).address);
    } catch (error) {
      setProblem(explain(error, "Could not create the mailbox.") ?? null);
    }
  }

  return (
    <section className="flex flex-col gap-6">
      <form onSubmit={(e) => void connect(e)} className="flex flex-col gap-3" autoComplete="off">
        <h2 className="text-lg font-medium">Connect a client&apos;s mailbox account</h2>
        <label className="flex flex-col gap-1 text-sm">
          Client id
          <input name="client" required className={FIELD} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          Connector
          <input name="connector" defaultValue="agentmail" required className={FIELD} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          Label
          <input name="label" required maxLength={100} className={FIELD} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          API key (sealed for this client, never shown again)
          <input
            name="key"
            type="password"
            required
            autoComplete="off"
            maxLength={500}
            className={FIELD}
          />
        </label>
        <button type="submit" className={BUTTON}>
          Connect
        </button>
        {connected && <p role="status">Connected. The connection id is {connected}.</p>}
      </form>
      <form onSubmit={(e) => void provision(e)} className="flex flex-col gap-3">
        <h2 className="text-lg font-medium">Create a mailbox</h2>
        <label className="flex flex-col gap-1 text-sm">
          Client id
          <input name="client" required className={FIELD} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          Connection id
          <input name="connection" required className={FIELD} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          Mailbox name
          <input name="username" required maxLength={64} className={FIELD} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          Display name
          <input name="display" required maxLength={100} className={FIELD} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          Dedicated to agent id (empty for a shared mailbox)
          <input name="agent" className={FIELD} />
        </label>
        <label className="flex items-center gap-2 text-sm">
          <input name="send" type="checkbox" />
          Allow that agent to send (a person still approves each message)
        </label>
        <button type="submit" className={BUTTON}>
          Create mailbox
        </button>
        {mailbox && <p role="status">Mailbox created: {mailbox}.</p>}
      </form>
      {problem && (
        <p role="alert" className="text-red-700">
          {problem}
        </p>
      )}
    </section>
  );
}

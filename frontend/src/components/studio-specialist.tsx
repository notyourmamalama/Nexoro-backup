"use client";

import { useState, type FormEvent } from "react";

import { addSpecialist, newSpecialist } from "../lib/api/studio";
import { useGuard } from "./use-guard";

const FIELD = "rounded-md border border-neutral-300 px-2 py-1 dark:border-neutral-700";

/** Staff add a specialist to a client. It joins the client's team reporting to the client's Lead; the server finds
 * the Lead and audits the change. */
export function StudioSpecialist() {
  const { explain } = useGuard();
  const [made, setMade] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function submit(form: FormEvent<HTMLFormElement>) {
    form.preventDefault();
    const data = new FormData(form.currentTarget);
    const text = (name: string) => String(data.get(name) ?? "");
    const request = newSpecialist(
      text("client"),
      text("name"),
      text("description"),
      text("instructions"),
      text("tier"),
      text("role"),
    );
    setMade(null);
    if (typeof request === "string") return setProblem(request);
    try {
      setProblem(null);
      setMade((await addSpecialist(request)).agent_id);
    } catch (error) {
      setProblem(explain(error, "Could not add the specialist.") ?? null);
    }
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3">
      <h2 className="text-lg font-medium">Add a specialist</h2>
      <label className="flex flex-col gap-1 text-sm">
        Client id
        <input name="client" required className={FIELD} />
      </label>
      <label className="flex flex-col gap-1 text-sm">
        Name
        <input name="name" required maxLength={100} className={FIELD} />
      </label>
      <label className="flex flex-col gap-1 text-sm">
        Role (optional)
        <input name="role" maxLength={100} className={FIELD} />
      </label>
      <label className="flex flex-col gap-1 text-sm">
        Description (optional)
        <input name="description" maxLength={1000} className={FIELD} />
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
      <button
        type="submit"
        className="w-fit rounded-md border border-neutral-300 px-3 py-1 text-sm dark:border-neutral-700"
      >
        Add specialist
      </button>
      {problem && (
        <p role="alert" className="text-red-700">
          {problem}
        </p>
      )}
      {made && (
        <p role="status">
          Specialist added. Its id is {made}. It reports to the client&apos;s Lead.
        </p>
      )}
    </form>
  );
}

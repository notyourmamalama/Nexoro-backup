"use client";

import { useState, type FormEvent } from "react";

import { assignSkill, removeSkill, skillChange } from "../lib/api/studio";
import { useGuard } from "./use-guard";

const FIELD = "rounded-md border border-neutral-300 px-2 py-1 dark:border-neutral-700";

/** Staff give one of a client's agents a skill version, or take the skill away. The agent may use only the tools its
 * skills grant, so after an assignment the page shows the tools the skill grants. The server audits each change. */
export function StudioSkills() {
  const { explain } = useGuard();
  const [done, setDone] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function submit(form: FormEvent<HTMLFormElement>) {
    form.preventDefault();
    const remove = (form.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "remove";
    const data = new FormData(form.currentTarget);
    const text = (name: string) => String(data.get(name) ?? "");
    const request = skillChange(
      text("client"),
      text("agent"),
      text("skill"),
      text("version"),
      remove,
    );
    setDone(null);
    if (typeof request === "string") return setProblem(request);
    try {
      setProblem(null);
      if (remove) {
        await removeSkill(request);
        setDone("Skill removed from the agent.");
      } else {
        const { tools } = await assignSkill(request);
        setDone(
          tools.length === 0
            ? "Skill assigned. It grants no tools."
            : `Skill assigned. The agent can now use: ${tools.join(", ")}.`,
        );
      }
    } catch (error) {
      setProblem(explain(error, "Could not change the agent's skills.") ?? null);
    }
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3">
      <h2 className="text-lg font-medium">Assign or remove a skill</h2>
      <label className="flex flex-col gap-1 text-sm">
        Client id
        <input name="client" required className={FIELD} />
      </label>
      <label className="flex flex-col gap-1 text-sm">
        Agent id
        <input name="agent" required className={FIELD} />
      </label>
      <label className="flex flex-col gap-1 text-sm">
        Skill id
        <input name="skill" required className={FIELD} />
      </label>
      <label className="flex flex-col gap-1 text-sm">
        Skill version (to assign)
        <input name="version" inputMode="numeric" className={FIELD} />
      </label>
      <div className="flex gap-2">
        <button
          type="submit"
          value="assign"
          className="w-fit rounded-md border border-neutral-300 px-3 py-1 text-sm dark:border-neutral-700"
        >
          Assign
        </button>
        <button
          type="submit"
          value="remove"
          className="w-fit rounded-md border border-neutral-300 px-3 py-1 text-sm dark:border-neutral-700"
        >
          Remove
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

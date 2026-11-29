"use client";

import { useEffect, useState, type FormEvent } from "react";

import {
  assignable,
  skillError,
  type AssignedSkill,
  type NewSkill,
  type Skill,
  type Tool,
} from "@/lib/api/agents";
import { assignSkill, createSkill, listSkills, unassignSkill } from "@/lib/api/agents-api";

const EMPTY: NewSkill = { name: "", description: "", instructions: "", tools: [] };
const field =
  "rounded-md border border-neutral-300 bg-transparent px-2 py-1 dark:border-neutral-700";

/** The agent's skills, and (for owners and members) assigning, removing and creating them. Every change
 *  reloads the agent's tool availability through `onChanged`, so the effect shows at once. */
export function SkillsPanel({
  tenantId,
  agentId,
  assigned,
  tools,
  canEdit,
  onChanged,
}: {
  tenantId: string;
  agentId: string;
  assigned: AssignedSkill[];
  tools: Tool[];
  canEdit: boolean;
  onChanged: () => void;
}) {
  const [all, setAll] = useState<Skill[]>([]);
  const [pick, setPick] = useState("");
  const [draft, setDraft] = useState<NewSkill>(EMPTY);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [rev, setRev] = useState(0);

  useEffect(() => {
    if (canEdit) listSkills(tenantId).then(setAll, () => setError("Could not load the skills."));
  }, [tenantId, canEdit, rev]);

  const options = assignable(all, assigned);
  const toolName = (id: string) => tools.find((t) => t.id === id)?.name ?? id;

  async function run(work: () => Promise<unknown>, fail: string) {
    setBusy(true);
    setError(null);
    try {
      await work();
      setRev((n) => n + 1);
      onChanged();
    } catch (e) {
      setError(e instanceof Error && e.message ? e.message : fail);
    } finally {
      setBusy(false);
    }
  }

  function create(event: FormEvent) {
    event.preventDefault();
    const problem = skillError(draft);
    if (problem) return setError(problem);
    void run(async () => {
      const made = await createSkill(tenantId, draft);
      await assignSkill(tenantId, agentId, made);
      setDraft(EMPTY);
    }, "Could not create that skill.");
  }

  return (
    <div className="flex flex-col gap-3">
      {assigned.length === 0 ? (
        <p className="text-sm text-neutral-500">No skills are assigned to this agent.</p>
      ) : (
        <ul className="flex flex-col gap-2 text-sm" data-testid="assigned-skills">
          {assigned.map((s) => (
            <li key={s.skill_id} className="flex items-start justify-between gap-2">
              <span>
                <span className="font-medium">{s.skill_name}</span>{" "}
                <span className="text-xs text-neutral-500">v{s.version}</span>
                <span className="block text-xs text-neutral-600 dark:text-neutral-400">
                  {s.skill.required_tools.length === 0
                    ? "Needs no tools."
                    : `Needs: ${s.skill.required_tools.map((t) => toolName(t.name)).join(", ")}`}
                </span>
              </span>
              {canEdit ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void run(
                      () => unassignSkill(tenantId, agentId, s.skill_id),
                      "Could not remove that skill.",
                    )
                  }
                  className="text-xs underline disabled:opacity-50"
                  aria-label={`Remove ${s.skill_name}`}
                >
                  Remove
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      )}

      {canEdit ? (
        <>
          {options.length > 0 ? (
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <select
                aria-label="Skill to assign"
                value={pick}
                onChange={(e) => setPick(e.target.value)}
                className={field}
              >
                <option value="">Choose a skill…</option>
                {options.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </select>
              <button
                type="button"
                disabled={busy || !pick}
                onClick={() => {
                  const skill = options.find((s) => s.id === pick);
                  if (skill)
                    void run(async () => {
                      await assignSkill(tenantId, agentId, skill);
                      setPick("");
                    }, "Could not assign that skill.");
                }}
                className="rounded-md border border-neutral-400 px-3 py-1 disabled:opacity-50"
              >
                Assign
              </button>
            </div>
          ) : null}

          <details>
            <summary className="cursor-pointer text-sm">Create a new skill for this agent</summary>
            <form onSubmit={create} className="mt-2 flex flex-col gap-2 text-sm">
              <input
                aria-label="Skill name"
                placeholder="Name"
                maxLength={100}
                value={draft.name}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                className={field}
              />
              <input
                aria-label="Skill description"
                placeholder="Short description (optional)"
                value={draft.description}
                onChange={(e) => setDraft({ ...draft, description: e.target.value })}
                className={field}
              />
              <textarea
                aria-label="What the skill does"
                placeholder="What should the agent do when it uses this skill?"
                rows={3}
                value={draft.instructions}
                onChange={(e) => setDraft({ ...draft, instructions: e.target.value })}
                className={field}
              />
              <fieldset className="flex flex-col gap-1">
                <legend className="text-xs text-neutral-600 dark:text-neutral-400">
                  Tools it needs (a tool also needs a connected account to be usable)
                </legend>
                {tools.map((t) => (
                  <label key={t.id} className="flex items-center gap-2 text-xs">
                    <input
                      type="checkbox"
                      checked={draft.tools.includes(t.id)}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          tools: e.target.checked
                            ? [...draft.tools, t.id]
                            : draft.tools.filter((x) => x !== t.id),
                        })
                      }
                    />
                    {t.name} <span className="text-neutral-500">({t.risk})</span>
                  </label>
                ))}
              </fieldset>
              <button
                type="submit"
                disabled={busy}
                className="self-start rounded-md bg-neutral-900 px-3 py-1 text-white disabled:opacity-50 dark:bg-neutral-100 dark:text-neutral-900"
              >
                Create and assign
              </button>
              <p className="text-xs text-neutral-500">
                The skill takes a text request and returns a text result.
              </p>
            </form>
          </details>
        </>
      ) : (
        <p className="text-xs text-neutral-500">Only owners and members can change skills.</p>
      )}
      {error ? (
        <p role="alert" className="text-sm text-red-700 dark:text-red-400">
          {error}
        </p>
      ) : null}
    </div>
  );
}

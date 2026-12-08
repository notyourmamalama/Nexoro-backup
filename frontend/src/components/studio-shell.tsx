"use client";

import { useEffect, useState, type FormEvent } from "react";

import {
  createClient,
  getAdminMe,
  newClient,
  studioAccess,
  type StudioAccess,
} from "../lib/api/studio";
import { signOutAndLeave } from "../lib/auth/session";
import { StudioConfigure } from "./studio-configure";
import { StudioEmergency } from "./studio-emergency";
import { StudioEntitlements } from "./studio-entitlements";
import { StudioMonitoring } from "./studio-monitoring";
import { StudioIntegrations } from "./studio-integrations";
import { StudioPermissions } from "./studio-permissions";
import { StudioSkills } from "./studio-skills";
import { StudioSpecialist } from "./studio-specialist";
import { useGuard } from "./use-guard";

/** Asks the backend who is staff (`/api/v1/admin/me`): the shell for staff, a refusal for everyone else, and
 * nothing of Studio while the answer is unknown or the check failed. */
export function StudioShell() {
  const { explain } = useGuard();
  const [access, setAccess] = useState<StudioAccess | null>(null);

  useEffect(() => {
    getAdminMe().then(
      (me) => setAccess(studioAccess(me)),
      // explain() sends a signed-out visitor to /login and returns null; any other failure is shown as a refusal or error
      (error: unknown) => {
        if (explain(error, "") !== null) setAccess(studioAccess(error));
      },
    );
  }, [explain]);

  const [made, setMade] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function create(form: FormEvent<HTMLFormElement>) {
    form.preventDefault();
    const data = new FormData(form.currentTarget);
    const text = (name: string) => String(data.get(name) ?? "");
    const client = newClient(text("owner"), text("status"), text("limit"));
    setMade(null);
    if (typeof client === "string") return setProblem(client);
    try {
      setProblem(null);
      setMade((await createClient(client)).tenant_id);
    } catch (error) {
      setProblem(explain(error, "Could not create the client.") ?? null);
    }
  }

  if (!access) return <p className="p-8 text-neutral-500">Checking access…</p>;
  if (access.kind === "error")
    return (
      <p role="alert" className="p-8 text-red-700">
        Could not check your access. Try again later.
      </p>
    );
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-4 px-4 py-16">
      <h1 className="text-2xl font-semibold">Master Studio</h1>
      {access.kind === "refused" ? (
        <p role="alert">This area is for Nexoro staff.</p>
      ) : (
        <>
          <p className="text-neutral-600 dark:text-neutral-400">
            Signed in as Nexoro staff. Moving or retiring agents is not available yet.
          </p>
          <form onSubmit={(e) => void create(e)} className="flex flex-col gap-3">
            <h2 className="text-lg font-medium">Create a client</h2>
            <label className="flex flex-col gap-1 text-sm">
              Owner&apos;s email (sends an invitation) or user id
              <input
                name="owner"
                required
                className="rounded-md border border-neutral-300 px-2 py-1 dark:border-neutral-700"
              />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              Status
              <select
                name="status"
                defaultValue="active"
                className="rounded-md border border-neutral-300 px-2 py-1 dark:border-neutral-700"
              >
                <option value="active">active</option>
                <option value="suspended">suspended</option>
              </select>
            </label>
            <label className="flex flex-col gap-1 text-sm">
              Token limit (empty for none)
              <input
                name="limit"
                inputMode="numeric"
                className="rounded-md border border-neutral-300 px-2 py-1 dark:border-neutral-700"
              />
            </label>
            <button
              type="submit"
              className="w-fit rounded-md border border-neutral-300 px-3 py-1 text-sm dark:border-neutral-700"
            >
              Create client
            </button>
            {problem && (
              <p role="alert" className="text-red-700">
                {problem}
              </p>
            )}
            {made && <p role="status">Client created. Its id is {made}.</p>}
          </form>
          <StudioSpecialist />
          <StudioConfigure />
          <StudioSkills />
          <StudioIntegrations />
          <StudioPermissions />
          <StudioEntitlements />
          <StudioMonitoring />
          <StudioEmergency />
          <button
            type="button"
            onClick={() => void signOutAndLeave()}
            className="w-fit rounded-md border border-neutral-300 px-3 py-1 text-sm dark:border-neutral-700"
          >
            Sign out
          </button>
        </>
      )}
    </main>
  );
}

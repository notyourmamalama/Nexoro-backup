import type { Metadata } from "next";

export const metadata: Metadata = { title: "Workspace · Nexoro" };

/**
 * Client Workspace (tenant-facing).
 * Authentication and tenant scoping are enforced by the backend; added in Phase 2.
 */
export default function WorkspaceHome() {
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-4 px-4 py-16">
      <h1 className="text-2xl font-semibold">Client Workspace</h1>
      <p className="text-neutral-600 dark:text-neutral-400">
        Placeholder. Teams, agents and chat arrive in later phases.
      </p>
    </main>
  );
}

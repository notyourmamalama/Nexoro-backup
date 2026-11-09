import type { Metadata } from "next";

export const metadata: Metadata = { title: "Master Studio · Nexoro" };

/**
 * Master Studio (platform administration).
 * Access control is enforced by the backend; it is added in Phase 2.
 */
export default function StudioHome() {
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-4 px-4 py-16">
      <h1 className="text-2xl font-semibold">Master Studio</h1>
      <p className="text-neutral-600 dark:text-neutral-400">
        Placeholder. Client, team and agent management arrive in Phase 3.
      </p>
    </main>
  );
}

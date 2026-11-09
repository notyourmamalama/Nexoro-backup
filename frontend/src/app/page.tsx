import Link from "next/link";

import { HealthStatus } from "@/components/health-status";

export default function Home() {
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-8 px-4 py-16">
      <header className="flex flex-col gap-2">
        <h1 className="text-3xl font-semibold tracking-tight">Nexoro</h1>
        <p className="text-neutral-600 dark:text-neutral-400">
          AI Workforce Management Platform — Phase 0 skeleton.
        </p>
      </header>

      <nav className="flex flex-col gap-3 sm:flex-row">
        <Link
          href="/studio"
          className="rounded-md border border-neutral-300 px-4 py-2 hover:bg-neutral-100 dark:border-neutral-700 dark:hover:bg-neutral-900"
        >
          Master Studio
        </Link>
        <Link
          href="/app"
          className="rounded-md border border-neutral-300 px-4 py-2 hover:bg-neutral-100 dark:border-neutral-700 dark:hover:bg-neutral-900"
        >
          Client Workspace
        </Link>
      </nav>

      <HealthStatus />
    </main>
  );
}

"use client";

import Link from "next/link";
import { useParams, usePathname } from "next/navigation";

const LINKS = [
  ["", "Workspace"],
  ["/tasks", "Tasks"],
  ["/approvals", "Approvals"],
  ["/replies", "Replies"],
  ["/team", "Team"],
  ["/usage", "Usage"],
  ["/integrations", "Integrations"],
] as const;

/** The same way around every workspace page. */
export function WorkspaceNav() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const path = usePathname();
  const root = `/app/${tenantId}`;
  return (
    <nav
      aria-label="Workspace"
      className="mx-auto flex w-full max-w-3xl flex-wrap gap-4 px-4 pt-4 text-sm"
    >
      {LINKS.map(([suffix, label]) => {
        const href = `${root}${suffix}`;
        const here = suffix ? path.startsWith(href) : path === root;
        return (
          <Link
            key={label}
            href={href}
            aria-current={here ? "page" : undefined}
            className={here ? "font-semibold underline" : "text-neutral-600 dark:text-neutral-400"}
          >
            {label}
          </Link>
        );
      })}
    </nav>
  );
}

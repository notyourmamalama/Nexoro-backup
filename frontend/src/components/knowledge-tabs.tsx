import Link from "next/link";

/** The two halves of Knowledge: whole documents, and the single facts agents are given. */
export function KnowledgeTabs({
  tenantId,
  here,
}: {
  tenantId: string;
  here: "documents" | "notes";
}) {
  const root = `/app/${tenantId}/knowledge`;
  return (
    <nav aria-label="Knowledge" className="flex gap-5 border-b border-(--line) text-sm">
      {(
        [
          ["documents", "Documents", root],
          ["notes", "Notes", `${root}/notes`],
        ] as const
      ).map(([id, label, href]) => (
        <Link
          key={id}
          href={href}
          aria-current={here === id ? "page" : undefined}
          className="-mb-px border-b-2 border-transparent py-2.5 text-(--muted) hover:text-(--ink) aria-[current=page]:border-(--accent) aria-[current=page]:text-(--ink)"
        >
          {label}
        </Link>
      ))}
    </nav>
  );
}

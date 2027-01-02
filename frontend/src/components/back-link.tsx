import Link from "next/link";

/** The way up from a page below a menu page, high enough for a finger. */
export function BackLink({ href, children }: { href: string; children: string }) {
  return (
    <Link
      href={href}
      className="-my-2 inline-flex min-h-10 items-center self-start text-sm text-(--muted) underline underline-offset-4"
    >
      ← {children}
    </Link>
  );
}

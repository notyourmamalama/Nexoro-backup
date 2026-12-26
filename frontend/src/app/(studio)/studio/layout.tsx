import { connection } from "next/server";
import { Suspense } from "react";

import { StudioShell } from "@/components/studio-shell";

import "./studio.css";

/** Section titles are read from the address at request time. Next asks for this marker to allow that, and it sits
 * here because the shell draws no page on the server. */
async function TitleAtRequest() {
  await connection();
  return null;
}

/** Master Studio (platform staff only). Access is decided by the backend; the shell only shows its answer. */
export default function StudioLayout({ children }: LayoutProps<"/studio">) {
  return (
    <>
      <Suspense fallback={<p className="p-8 text-neutral-500">Checking access…</p>}>
        <StudioShell>{children}</StudioShell>
      </Suspense>
      <Suspense>
        <TitleAtRequest />
      </Suspense>
    </>
  );
}

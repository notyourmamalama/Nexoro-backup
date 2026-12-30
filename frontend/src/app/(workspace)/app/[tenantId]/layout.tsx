import { Suspense } from "react";

import { WorkspaceShell } from "@/components/workspace-shell";

export default function TenantLayout({ children }: LayoutProps<"/app/[tenantId]">) {
  return (
    <Suspense fallback={<p className="p-8 text-neutral-500">Loading your workspace…</p>}>
      <WorkspaceShell>{children}</WorkspaceShell>
    </Suspense>
  );
}

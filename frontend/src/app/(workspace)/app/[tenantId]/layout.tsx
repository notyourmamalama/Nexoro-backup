import { Suspense } from "react";

import { WorkspaceNav } from "@/components/workspace-nav";

export default function TenantLayout({ children }: LayoutProps<"/app/[tenantId]">) {
  return (
    <>
      <Suspense>
        <WorkspaceNav />
      </Suspense>
      {children}
    </>
  );
}

import type { Metadata } from "next";

import { StudioWorkspacePage } from "@/components/studio-workspace";

export const metadata: Metadata = { title: "Client workspace · Master Studio" };

// drawn only after the access check in the layout, on purpose
export const instant = false;

export default function WorkspacePage() {
  return <StudioWorkspacePage />;
}

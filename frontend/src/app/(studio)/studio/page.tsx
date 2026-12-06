import type { Metadata } from "next";

import { StudioShell } from "@/components/studio-shell";

export const metadata: Metadata = { title: "Master Studio · Nexoro" };

/** Master Studio (platform staff only). Access is decided by the backend; the shell only shows its answer. */
export default function StudioHome() {
  return <StudioShell />;
}

import type { Metadata } from "next";

import { StudioDashboard } from "@/components/studio-dashboard";

export const metadata: Metadata = { title: "Master Studio · Nexoro" };

// drawn only after the access check in the layout, on purpose
export const instant = false;

export default function StudioHome() {
  return <StudioDashboard />;
}

import type { Metadata } from "next";

import { ResetPassword } from "@/components/reset-password";

export const metadata: Metadata = { title: "New password · Nexoro", referrer: "no-referrer" };

export default function ResetPage() {
  return <ResetPassword to="client" />;
}

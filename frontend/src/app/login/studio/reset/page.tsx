import type { Metadata } from "next";

import { ResetPassword } from "@/components/reset-password";

export const metadata: Metadata = {
  title: "New password · Master Studio",
  referrer: "no-referrer",
};

export default function StudioResetPage() {
  return <ResetPassword to="studio" />;
}

import type { Metadata } from "next";

import { ResetPassword } from "@/components/reset-password";

export const metadata: Metadata = { title: "Your invitation · Nexoro", referrer: "no-referrer" };

export default function AcceptInvitePage() {
  return <ResetPassword to="client" link="invite" />;
}

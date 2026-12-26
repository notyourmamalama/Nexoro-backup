import type { Metadata } from "next";

import { SignIn } from "@/components/sign-in";

export const metadata: Metadata = { title: "Sign in · Master Studio" };

/** Only the wording and where it leads differ: the backend decides who may use Studio. */
export default function StudioLoginPage() {
  return <SignIn to="studio" />;
}

import type { Metadata } from "next";

import { SignIn } from "@/components/sign-in";

export const metadata: Metadata = { title: "Sign in · Nexoro" };

export default function LoginPage() {
  return <SignIn to="client" />;
}

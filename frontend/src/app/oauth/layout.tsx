import type { Metadata } from "next";

export const metadata: Metadata = { title: "Connect an account · Nexoro" };

/** Only here for the title: the page itself runs in the browser and cannot set one. */
export default function Layout({ children }: { children: React.ReactNode }) {
  return children;
}

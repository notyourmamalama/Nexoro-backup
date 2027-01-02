import type { Metadata } from "next";

import "./workspace.css";

export const metadata: Metadata = { title: "Your workspaces · Nexoro" };

/** The client workspace's look, around its loading screens too: always light, whatever the device is set to. */
export default function WorkspaceLayout({ children }: { children: React.ReactNode }) {
  return <div className="office flex flex-1 flex-col">{children}</div>;
}

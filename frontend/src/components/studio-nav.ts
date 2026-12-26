/** Master Studio's sections, in the order of the sidebar. There is one staff role (`is_platform_admin`), so whoever may
 * open Studio may open every section; the server still decides on each request. */

export type StudioItem = {
  /** the address after /studio ("" is the dashboard) */
  slug: string;
  label: string;
  icon: string;
  /** the backend has nothing for this section yet: the page says so */
  missing?: true;
};

export const STUDIO_NAV: { group: string; items: StudioItem[] }[] = [
  { group: "Overview", items: [{ slug: "", label: "Dashboard", icon: "grid" }] },
  {
    group: "Clients",
    items: [
      { slug: "workspaces", label: "Client Workspaces", icon: "building" },
      { slug: "client", label: "Client Details", icon: "file" },
      { slug: "invitations", label: "Invitations", icon: "mail" },
    ],
  },
  {
    group: "AI Workforce",
    items: [
      { slug: "agents", label: "Agent Management", icon: "users" },
      { slug: "templates", label: "Agent Templates", icon: "copy", missing: true },
      { slug: "skills", label: "Skills & Capabilities", icon: "tool" },
      { slug: "activity", label: "Agent Activity", icon: "pulse" },
    ],
  },
  {
    group: "Platform",
    items: [
      { slug: "integrations", label: "Integrations", icon: "plug" },
      { slug: "providers", label: "Model Providers", icon: "server" },
      { slug: "routing", label: "Model Routing", icon: "route", missing: true },
      { slug: "usage", label: "Usage & Budgets", icon: "bars" },
      { slug: "files", label: "Files & Storage", icon: "folder", missing: true },
    ],
  },
  {
    group: "Security",
    items: [
      { slug: "permissions", label: "Permissions", icon: "key" },
      { slug: "audit", label: "Audit Logs", icon: "list", missing: true },
      { slug: "approvals", label: "Approvals", icon: "check" },
      { slug: "emergency", label: "Emergency Controls", icon: "stop" },
    ],
  },
  {
    group: "System",
    items: [
      { slug: "settings", label: "Platform Settings", icon: "sliders" },
      { slug: "health", label: "Health & Reliability", icon: "shield" },
    ],
  },
];

export const STUDIO_ITEMS = STUDIO_NAV.flatMap((g) => g.items);

/** The section an address belongs to: a workspace's own page is part of Client Workspaces. */
export function currentItem(path: string): StudioItem {
  const slug = path.split("/")[2] ?? "";
  return STUDIO_ITEMS.find((i) => i.slug === slug) ?? STUDIO_ITEMS[0];
}

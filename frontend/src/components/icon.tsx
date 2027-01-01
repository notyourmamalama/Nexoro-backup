/** The workspace's outline icons: one stroke weight, drawn on a 24px grid. Decorative; the control has the label. */

const PATHS = {
  overview: "M4 4h6v7H4zM14 4h6v4h-6zM14 12h6v8h-6zM4 15h6v5H4z",
  team: "M12 3.5a2.5 2.5 0 1 1 0 5 2.5 2.5 0 0 1 0-5zM12 8.5v4M5.5 16v-3.5h13V16M5.5 16a2 2 0 1 1 0 4 2 2 0 0 1 0-4zM18.5 16a2 2 0 1 1 0 4 2 2 0 0 1 0-4z",
  tasks: "M5 4h14v16H5zM8.5 12l2.5 2.5 4.5-5",
  activity: "M3 12h4l3-7 4 14 3-7h4",
  files: "M7 3h7l4 4v14H7zM14 3v4h4M10 12h5M10 16h5",
  knowledge: "M5 19.5v-14A2.5 2.5 0 0 1 7.5 3H19v14H7.5a2.5 2.5 0 0 0 0 4H19v-4M9 7.5h6",
  approvals: "M12 3l7 3v5c0 5-3 8-7 10-4-2-7-5-7-10V6zM9 11.5l2.2 2.2L15.2 9.7",
  settings:
    "M4 7h9M17 7h3M4 17h3M11 17h9M15 5a2 2 0 1 1 0 4 2 2 0 0 1 0-4zM9 15a2 2 0 1 1 0 4 2 2 0 0 1 0-4z",
  replies: "M4 5.5h16v13H4zM4 6.5l8 6.5 8-6.5",
  integrations: "M9 3v5M15 3v5M6.5 8h11v3a5.5 5.5 0 0 1-11 0zM12 16.5V21",
  usage: "M5 20v-7M12 20V4M19 20v-10",
  search: "M11 4.5a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13zM16 16l4.5 4.5",
  bell: "M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 1.5h-15zM10 20.5h4",
  person: "M12 4a4 4 0 1 1 0 8 4 4 0 0 1 0-8zM4.5 20.5c.8-4 3.6-6 7.5-6s6.7 2 7.5 6",
  menu: "M4 7h16M4 12h16M4 17h16",
  collapse: "M4 4.5h16v15H4zM9.5 4.5v15M16 9.5L13.5 12l2.5 2.5",
  close: "M6 6l12 12M18 6L6 18",
  chat: "M4 5h16v11.5h-9L7 20v-3.5H4z",
  previous: "M14.5 5.5L8 12l6.5 6.5",
  next: "M9.5 5.5L16 12l-6.5 6.5",
  send: "M12 19.5V5M6 11l6-6 6 6",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name, className = "size-5" }: { name: IconName; className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
      className={`shrink-0 ${className}`}
    >
      <path d={PATHS[name]} />
    </svg>
  );
}

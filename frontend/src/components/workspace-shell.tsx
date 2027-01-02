"use client";

import Image from "next/image";
import Link from "next/link";
import { useParams, usePathname } from "next/navigation";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";

import { CommandSearch } from "@/components/command-search";
import { Notifications } from "@/components/dashboard-view";
import { Icon, type IconName } from "@/components/icon";
import { Retry } from "@/components/load-error";
import { NOTICE_ACTION, NOTICE_LINK, NoticePage } from "@/components/notice-page";
import { OfficeProvider, useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import { notices } from "@/lib/api/dashboard";
import { workspaceLabel } from "@/lib/api/nexoro";
import { getMarks, isUnread, markRead, type Marks } from "@/lib/api/notices";
import { signOutAndLeave } from "@/lib/auth/session";

type Item = readonly [path: string, label: string, icon: IconName];
const NAV: Item[] = [
  ["", "Overview", "overview"],
  ["/team", "AI Workforce", "team"],
  ["/chats", "Chats", "chat"],
  ["/tasks", "Tasks", "tasks"],
  ["/activity", "Activity", "activity"],
  ["/files", "Files", "files"],
  ["/knowledge", "Knowledge", "knowledge"],
  ["/approvals", "Approvals", "approvals"],
  ["/settings", "Settings", "settings"],
];
const TOOLS: Item[] = [
  ["/replies", "Replies", "replies"],
  ["/integrations", "Integrations", "integrations"],
  ["/usage", "Usage", "usage"],
];

/** All the server lets a viewer read. Only for the menu and the wording: the server decides. */
const VIEWER = ["/team", "/settings"];
const useRole = () => {
  const { tenantId, me } = useOffice();
  return me?.memberships.find((m) => m.tenant_id === tenantId)?.role;
};
function useItems(items: Item[]): Item[] {
  return useRole() === "viewer" ? items.filter(([suffix]) => VIEWER.includes(suffix)) : items;
}

// Whether the sidebar is narrow, remembered in this browser.
const KEY = "nexoro.sidebar";
let narrow: boolean | null = null;
const listeners = new Set<() => void>();
function isNarrow(): boolean {
  if (narrow === null) {
    try {
      narrow = window.localStorage.getItem(KEY) === "narrow";
    } catch {
      narrow = false; // storage blocked: the choice lasts until the page is closed
    }
  }
  return narrow;
}
function setNarrow(value: boolean) {
  narrow = value;
  try {
    window.localStorage.setItem(KEY, value ? "narrow" : "wide");
  } catch {
    // as above
  }
  listeners.forEach((f) => f());
}
const subscribe = (f: () => void) => {
  listeners.add(f);
  return () => void listeners.delete(f);
};

function Mark({ size }: { size: number }) {
  return (
    <span
      className="grid shrink-0 place-items-center rounded-xl border border-(--line) bg-white"
      style={{ width: size, height: size }}
    >
      <Image src="/nexoro-logo.png" alt="" width={size * 0.84} height={size * 0.84} priority />
    </span>
  );
}

/** `label` is the class of every label, so the caller decides when they show. */
function Items({ items, label }: { items: Item[]; label: string }) {
  const { tenantId, waiting } = useOffice();
  const shown = useItems(items);
  const path = usePathname();
  const root = `/app/${tenantId}`;
  return (
    <ul className="flex flex-col gap-1">
      {shown.map(([suffix, text, icon]) => {
        const href = `${root}${suffix}`;
        const here = suffix ? path === href || path.startsWith(`${href}/`) : path === root;
        const count = suffix === "/approvals" && waiting ? waiting : 0;
        return (
          <li key={suffix}>
            <Link
              href={href}
              title={text}
              aria-current={here ? "page" : undefined}
              className={`relative flex h-10 items-center gap-3 overflow-hidden rounded-xl px-2.5 text-sm whitespace-nowrap transition-colors ${here ? "bg-(--accent-soft) font-medium text-(--accent)" : "text-(--muted) hover:bg-neutral-100 hover:text-(--ink)"}`}
            >
              <Icon name={icon} />
              <span className={label}>{text}</span>
              {count > 0 ? (
                <>
                  <span
                    aria-hidden
                    className="absolute top-2 left-7 size-2 rounded-full bg-(--wait)"
                  />
                  <span className={`ml-auto text-xs text-(--wait) ${label}`}>
                    {count}
                    <span className="sr-only"> waiting</span>
                  </span>
                </>
              ) : null}
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

function Sidebar() {
  const small = useSyncExternalStore(subscribe, isNarrow, () => false);
  // Tablets always get the narrow rail; from the laptop width up it is the person's choice.
  const label = `opacity-0 transition-opacity duration-200 ${small ? "" : "lg:opacity-100"}`;
  return (
    <aside
      data-narrow={small}
      className={`sticky top-0 hidden h-dvh w-17 shrink-0 flex-col gap-6 overflow-hidden border-r border-(--line) px-3 py-4 transition-[width] duration-300 ease-(--ease) md:flex ${small ? "" : "lg:w-58"}`}
    >
      <Link
        href="/app"
        title="Nexoro: your workspaces"
        className="flex items-center gap-3 rounded-xl whitespace-nowrap"
      >
        <Mark size={42} />
        <span className={label}>
          <span className="block font-semibold tracking-tight">Nexoro</span>
          <span className="block text-xs text-(--muted)">AI office</span>
        </span>
      </Link>
      <nav aria-label="Workspace">
        <Items items={NAV} label={label} />
      </nav>
      <button
        type="button"
        onClick={() => setNarrow(!small)}
        aria-expanded={!small}
        aria-label={small ? "Expand the sidebar" : "Collapse the sidebar"}
        title={small ? "Expand" : "Collapse"}
        className="mt-auto hidden h-10 cursor-pointer items-center gap-3 rounded-xl px-2.5 text-sm whitespace-nowrap text-(--muted) transition-colors hover:text-(--ink) lg:flex"
      >
        <Icon
          name="collapse"
          className={`size-5 transition-transform duration-300 ${small ? "-scale-x-100" : ""}`}
        />
        <span className={label}>Collapse</span>
      </button>
    </aside>
  );
}

/** Phones: the same navigation, plus the tool shortcuts the toolbar has no room for. */
function Drawer() {
  const dialog = useRef<HTMLDialogElement>(null);
  const path = usePathname();
  useEffect(() => dialog.current?.close(), [path]);
  return (
    <>
      <button
        type="button"
        aria-label="Open the menu"
        onClick={() => dialog.current?.showModal()}
        className="grid size-10 cursor-pointer place-items-center rounded-xl md:hidden"
      >
        <Icon name="menu" />
      </button>
      <dialog
        ref={dialog}
        aria-label="Menu"
        onClick={(e) => {
          const at = e.target as Element;
          if (at === e.currentTarget || at.closest("a, button")) e.currentTarget.close();
        }}
        className="fixed inset-y-0 left-0 m-0 h-dvh max-h-none w-72 overflow-y-auto border-r border-(--line) bg-(--canvas) [--from:-24px_0]"
      >
        <div className="flex min-h-full flex-col gap-6 p-4">
          <div className="flex items-center gap-3">
            <Mark size={42} />
            <span className="font-semibold tracking-tight">Nexoro</span>
            <button
              type="button"
              aria-label="Close the menu"
              className="ml-auto grid size-10 place-items-center"
            >
              <Icon name="close" />
            </button>
          </div>
          <nav aria-label="Workspace" className="flex flex-col gap-4">
            <Items items={NAV} label="" />
            <hr className="border-(--line)" />
            <Items items={TOOLS} label="" />
          </nav>
        </div>
      </dialog>
    </>
  );
}

const square =
  "relative grid size-10 shrink-0 cursor-pointer place-items-center rounded-xl text-(--muted) transition-colors hover:bg-neutral-100 hover:text-(--ink)";
const menu =
  "menu max-h-[70dvh] w-[min(22rem,calc(100vw-2rem))] overflow-y-auto rounded-2xl border border-(--line) bg-(--surface) p-5 shadow-(--lift)";
/** Following a link puts the menu away. */
const leave = (e: React.MouseEvent<HTMLElement>) => {
  if ((e.target as Element).closest("a")) e.currentTarget.hidePopover();
};

function Toolbar() {
  const { tenantId, tasks, approvals, waiting, me, name, names, now, marks, setMarks } =
    useOffice();
  const { explain } = useGuard();
  const [unsaved, setUnsaved] = useState<string | null>(null);
  const path = usePathname();
  const root = `/app/${tenantId}`;
  const role = useRole();
  const tools = useItems(TOOLS);
  const pages = useItems([...NAV, ...TOOLS]);
  const unread = marks
    ? notices(
        tasks.state === "ok" ? tasks.data : [],
        approvals.state === "ok" ? approvals.data : [],
        now,
        marks.off,
      ).filter((n) => isUnread(n, marks)).length
    : (waiting ?? 0); // what was seen is not known: at least say what waits
  const keep = (next: Promise<Marks>) =>
    next.then(
      (saved) => {
        setMarks(saved);
        setUnsaved(null);
      },
      (e: unknown) => setUnsaved(explain(e, "Could not save what you have read.")),
    );
  return (
    <header className="toolbar sticky top-0 z-20 flex h-17 shrink-0 items-center gap-2 border-b border-(--line) bg-(--canvas)/70 px-3 backdrop-blur-xl sm:gap-3 sm:px-5">
      <Drawer />
      <nav aria-label="Tools" className="hidden gap-2 md:flex">
        {tools.map(([suffix, text, icon]) => {
          const here = path.startsWith(`${root}${suffix}`);
          return (
            <Link
              key={suffix}
              href={`${root}${suffix}`}
              aria-label={text}
              title={text}
              aria-current={here ? "page" : undefined}
              className={`${square} border border-(--line) ${here ? "bg-(--accent-soft) text-(--accent)" : "bg-(--surface)/60"}`}
            >
              <Icon name={icon} />
            </Link>
          );
        })}
      </nav>

      <div className="flex flex-1 justify-end sm:justify-center">
        <CommandSearch pages={pages.map(([p, label]) => [p, label] as const)} />
      </div>

      <button
        type="button"
        popoverTarget="notices"
        hidden={role === "viewer"}
        aria-label={
          unread ? `Notifications: ${unread} ${marks ? "new" : "waiting"}` : "Notifications"
        }
        title="Notifications"
        className={square}
      >
        <Icon name="bell" />
        {unread ? (
          <span
            aria-hidden
            className="absolute top-0.5 right-0 grid h-4.5 min-w-4.5 place-items-center rounded-full bg-(--accent) px-1 text-[0.6875rem] font-medium text-white"
          >
            {unread > 99 ? "99+" : unread}
          </span>
        ) : null}
      </button>
      <div
        id="notices"
        popover="auto"
        onClick={leave}
        // what was read on another device meanwhile; a failed look changes nothing
        onToggle={(e) => e.newState === "open" && getMarks(tenantId).then(setMarks, () => {})}
        className={menu}
      >
        <Notifications
          tenantId={tenantId}
          tasks={tasks}
          approvals={approvals}
          now={now}
          marks={marks}
          decides={role !== "member"}
          onRead={(seen) => void keep(markRead(tenantId, seen))}
          problem={unsaved}
        />
      </div>

      <button
        type="button"
        popoverTarget="account"
        aria-label="Your account"
        title="Your account"
        className={square}
      >
        <Icon name="person" />
      </button>
      <div id="account" popover="auto" onClick={leave} className={`${menu} text-sm`}>
        <p className="font-medium break-words">{workspaceLabel(name, tenantId)}</p>
        <p className="text-xs text-(--muted) capitalize">{role ?? "Signed in"}</p>
        {me ? (
          <p className="text-xs break-words text-(--muted)">
            {names[me.user_id] ?? `Account ${me.user_id.slice(0, 8)}`}
          </p>
        ) : null}
        <ul className="mt-3 flex flex-col gap-1 border-t border-(--line) pt-3">
          {me && me.memberships.length > 1 ? (
            <li>
              <Link href="/app" className="block rounded-lg px-2 py-1.5 hover:bg-(--accent-soft)">
                Switch workspace
              </Link>
            </li>
          ) : null}
          <li>
            <Link
              href={`${root}/settings/account`}
              className="block rounded-lg px-2 py-1.5 hover:bg-(--accent-soft)"
            >
              My account
            </Link>
          </li>
          <li>
            <Link
              href={`${root}/settings`}
              className="block rounded-lg px-2 py-1.5 hover:bg-(--accent-soft)"
            >
              Settings
            </Link>
          </li>
          <li>
            <button
              type="button"
              onClick={() => void signOutAndLeave()}
              className="w-full cursor-pointer rounded-lg px-2 py-1.5 text-left hover:bg-(--accent-soft)"
            >
              Sign out
            </button>
          </li>
        </ul>
      </div>

      <div className="flex items-center gap-3 border-l border-(--line) pl-3 sm:pl-4">
        <span className="hidden text-right text-xs xl:block">
          <span className="block max-w-[14rem] truncate text-sm font-medium">
            {workspaceLabel(name, tenantId)}
          </span>
          <span className="block text-(--muted)">Your AI office</span>
        </span>
        <Mark size={40} />
      </div>
    </header>
  );
}

/** An address of a workspace this person is not in: one message, not an empty office. The server refuses it anyway. */
function Members({ children }: { children: React.ReactNode }) {
  const { tenantId, me } = useOffice();
  if (!me || me.memberships.some((m) => m.tenant_id === tenantId)) return children;
  return (
    <NoticePage
      title="You cannot open this workspace"
      text="You are not a member of it, it is closed at the moment, or the address is wrong. Ask its owner. If you are the owner, ask Nexoro."
    >
      <Link href="/app" className={NOTICE_ACTION}>
        Your workspaces
      </Link>
      <button type="button" onClick={() => void signOutAndLeave()} className={NOTICE_LINK}>
        Sign out
      </button>
    </NoticePage>
  );
}

/** A page whose data the server keeps from viewers: said once, instead of an error for each part of it. */
function Page({ children }: { children: React.ReactNode }) {
  const { tenantId } = useOffice();
  const role = useRole();
  const path = usePathname();
  const root = `/app/${tenantId}`;
  if (role !== "viewer" || VIEWER.some((p) => path.startsWith(`${root}${p}`))) return children;
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col items-start gap-4 px-4 py-10">
      <h1 className="text-2xl font-semibold tracking-tight">You can view the team</h1>
      <p className="text-sm text-(--muted)">
        Your role is viewer: you see the agents of this workspace, but not its tasks, conversations
        or approvals. Ask an owner to make you a member if you need them.
      </p>
      <Link
        href={`${root}/team`}
        className="inline-flex min-h-10 items-center rounded-xl bg-(--accent) px-4 text-sm font-medium text-white"
      >
        Open AI Workforce
      </Link>
    </main>
  );
}

/** The frame around every page of one client workspace. */
export function WorkspaceShell({ children }: { children: React.ReactNode }) {
  const { tenantId } = useParams<{ tenantId: string }>();
  const [attempt, setAttempt] = useState(0); // a new one starts the office and its page afresh
  return (
    <Retry value={() => setAttempt((n) => n + 1)}>
      <OfficeProvider key={`${tenantId}/${attempt}`} tenantId={tenantId}>
        <Members>
          <div className="flex flex-1">
            <Sidebar />
            <div className="flex min-w-0 flex-1 flex-col">
              <Toolbar />
              <Page>{children}</Page>
            </div>
          </div>
        </Members>
      </OfficeProvider>
    </Retry>
  );
}

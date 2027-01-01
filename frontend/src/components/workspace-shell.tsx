"use client";

import Image from "next/image";
import Link from "next/link";
import { useParams, usePathname } from "next/navigation";
import { useCallback, useEffect, useRef, useSyncExternalStore } from "react";

import { CommandSearch } from "@/components/command-search";
import { Notifications } from "@/components/dashboard-view";
import { Icon, type IconName } from "@/components/icon";
import { OfficeProvider, useOffice, usePoll } from "@/components/office-provider";
import { getSubscription, overdueNotice } from "@/lib/api/nexoro";
import { signOutAndLeave } from "@/lib/auth/session";

type Item = readonly [path: string, label: string, icon: IconName];
const NAV: Item[] = [
  ["", "Overview", "overview"],
  ["/team", "AI Workforce", "team"],
  ["/tasks", "Tasks", "tasks"],
  ["/activity", "Activity", "activity"],
  ["/files", "Files", "files"],
  ["/approvals", "Approvals", "approvals"],
  ["/settings", "Settings", "settings"],
];
const TOOLS: Item[] = [
  ["/replies", "Replies", "replies"],
  ["/integrations", "Integrations", "integrations"],
  ["/usage", "Usage", "usage"],
];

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
  const path = usePathname();
  const root = `/app/${tenantId}`;
  return (
    <ul className="flex flex-col gap-1">
      {items.map(([suffix, text, icon]) => {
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
                    <span className="sr-only"> waiting for you</span>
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
  const { tenantId, tasks, approvals, waiting, me, now } = useOffice();
  const path = usePathname();
  const root = `/app/${tenantId}`;
  const role = me?.memberships.find((m) => m.tenant_id === tenantId)?.role;
  return (
    <header className="toolbar sticky top-0 z-20 flex h-17 shrink-0 items-center gap-2 border-b border-(--line) bg-(--canvas)/70 px-3 backdrop-blur-xl sm:gap-3 sm:px-5">
      <Drawer />
      <nav aria-label="Tools" className="hidden gap-2 md:flex">
        {TOOLS.map(([suffix, text, icon]) => {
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
        <CommandSearch pages={[...NAV, ...TOOLS].map(([p, label]) => [p, label] as const)} />
      </div>

      <button
        type="button"
        popoverTarget="notices"
        aria-label={waiting ? `Notifications: ${waiting} waiting for you` : "Notifications"}
        title="Notifications"
        className={square}
      >
        <Icon name="bell" />
        {waiting ? (
          <span aria-hidden className="absolute top-2 right-2 size-2 rounded-full bg-(--wait)" />
        ) : null}
      </button>
      <div id="notices" popover="auto" onClick={leave} className={menu}>
        <Notifications tenantId={tenantId} tasks={tasks} approvals={approvals} now={now} />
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
        <p className="font-medium capitalize">{role ?? "Signed in"}</p>
        {me ? <p className="text-xs text-(--muted)">Account {me.user_id.slice(0, 8)}</p> : null}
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
          <span className="block text-sm font-medium">Your AI office</span>
          <span className="block text-(--muted)">Workspace {tenantId.slice(0, 8)}</span>
        </span>
        <Mark size={40} />
      </div>
    </header>
  );
}

/** Owners only: a payment is overdue, and when the access ends. A failed read shows nothing. */
function Overdue() {
  const { tenantId, me } = useOffice();
  const owner = me?.memberships.find((m) => m.tenant_id === tenantId)?.role === "owner";
  const load = useCallback(() => getSubscription(tenantId), [tenantId]);
  const read = usePoll(load, "", 300_000, { on: owner, keep: true });
  const text = read.state === "ok" ? overdueNotice(read.data) : null;
  return text ? (
    <p role="status" className="border-b border-(--line) bg-(--wait)/15 px-5 py-2.5 text-sm">
      {text}
    </p>
  ) : null;
}

/** The frame around every page of one client workspace. */
export function WorkspaceShell({ children }: { children: React.ReactNode }) {
  const { tenantId } = useParams<{ tenantId: string }>();
  return (
    <OfficeProvider key={tenantId} tenantId={tenantId}>
      <div className="flex flex-1">
        <Sidebar />
        <div className="flex min-w-0 flex-1 flex-col">
          <Toolbar />
          <Overdue />
          {children}
        </div>
      </div>
    </OfficeProvider>
  );
}

"use client";

import Image from "next/image";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import { getAdminMe, studioAccess, type StudioAccess } from "../lib/api/studio";
import { overall, type Overall } from "../lib/api/studio-view";
import { signOutAndLeave } from "../lib/auth/session";
import { currentItem, STUDIO_NAV } from "./studio-nav";
import { StudioProvider, useStudio } from "./studio-store";
import { Icon, Pill, when, type Tone } from "./studio-ui";
import { useGuard } from "./use-guard";

/** Asks the backend who is staff (`/api/v1/admin/me`): the shell for staff, a refusal for everyone else, and
 * nothing of Studio while the answer is unknown or the check failed. */
export function StudioShell({ children }: { children: ReactNode }) {
  const { explain } = useGuard();
  const [access, setAccess] = useState<StudioAccess | null>(null);
  const [userId, setUserId] = useState("");

  useEffect(() => {
    getAdminMe().then(
      (me) => {
        setUserId(me.user_id);
        setAccess(studioAccess(me));
      },
      // explain() sends a signed-out visitor to /login and returns null; any other failure is shown as a refusal or error
      (error: unknown) => {
        if (explain(error, "") !== null) setAccess(studioAccess(error));
      },
    );
  }, [explain]);

  if (access?.kind !== "staff")
    return (
      <div className="studio items-center justify-center p-8">
        {!access ? (
          <p className="st-muted">Checking access…</p>
        ) : (
          <div role="alert" className="flex max-w-sm flex-col items-start gap-3">
            <p>
              {access.kind === "refused"
                ? "This area is for Nexoro staff."
                : "Could not check your access. Try again later."}
            </p>
            <button type="button" className="st-btn" onClick={() => void signOutAndLeave()}>
              Sign out
            </button>
          </div>
        )}
      </div>
    );
  return (
    <StudioProvider userId={userId}>
      <Frame>{children}</Frame>
    </StudioProvider>
  );
}

const OVERALL: Record<Overall, { tone: Tone; label: string }> = {
  checking: { tone: "none", label: "Checking the platform…" },
  healthy: { tone: "ok", label: "Platform healthy" },
  degraded: { tone: "warn", label: "Platform degraded" },
  stopped: { tone: "bad", label: "All execution stopped" },
  down: { tone: "bad", label: "API not answering" },
  unknown: { tone: "none", label: "Platform state unknown" },
};

const COLLAPSED = "nexoro.studio.sidebar";

function Frame({ children }: { children: ReactNode }) {
  const path = usePathname();
  const { platform } = useStudio();
  const here = currentItem(path);
  const [open, setOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return window.localStorage.getItem(COLLAPSED) === "yes";
    } catch {
      return false;
    }
  });
  const state = OVERALL[overall(platform)];

  function collapse() {
    setCollapsed(!collapsed);
    try {
      window.localStorage.setItem(COLLAPSED, collapsed ? "no" : "yes");
    } catch {
      // storage blocked: the choice lasts as long as the page
    }
  }

  return (
    <div className="studio" onKeyDown={(e) => e.key === "Escape" && setOpen(false)}>
      <a
        href="#studio-main"
        className="st-btn sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50"
      >
        Skip to content
      </a>
      <aside id="studio-side" className="st-side" data-collapsed={collapsed} data-open={open}>
        <div className="flex h-[60px] shrink-0 items-center gap-3 px-[14px]">
          <Image
            src="/nexoro-mark.png"
            alt=""
            width={32}
            height={32}
            className="size-8 shrink-0 rounded-md bg-white object-contain"
          />
          <p className="st-label leading-tight whitespace-nowrap">
            <span className="block font-semibold tracking-[0.04em]">Nexoro</span>
            <span className="block text-[13px] text-(--side-muted)">Master Studio</span>
          </p>
        </div>
        <nav aria-label="Master Studio">
          {STUDIO_NAV.map(({ group, items }) => (
            <div key={group}>
              <p className="st-group">{group}</p>
              <ul>
                {items.map((item) => (
                  <li key={item.slug}>
                    <Link
                      href={item.slug === "" ? "/studio" : `/studio/${item.slug}`}
                      className="st-link"
                      title={collapsed ? item.label : undefined}
                      aria-label={item.missing ? `${item.label} (not available yet)` : item.label}
                      aria-current={item === here ? "page" : undefined}
                      data-missing={item.missing}
                      onClick={() => setOpen(false)}
                    >
                      <Icon name={item.icon} />
                      <span className="st-label">{item.label}</span>
                    </Link>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </nav>
        <div className="border-t border-(--side-line) p-[10px]">
          <button
            type="button"
            className="st-link st-only-large w-full cursor-pointer"
            aria-expanded={!collapsed}
            aria-controls="studio-side"
            aria-label={collapsed ? "Expand the sidebar" : "Collapse the sidebar"}
            onClick={collapse}
          >
            <Icon name="panel" />
            <span className="st-label">Collapse</span>
          </button>
          <button
            type="button"
            className="st-link w-full cursor-pointer"
            aria-label="Sign out"
            onClick={() => void signOutAndLeave()}
          >
            <Icon name="out" />
            <span className="st-label">Sign out</span>
          </button>
        </div>
      </aside>
      {open ? <div className="st-scrim st-only-small" onClick={() => setOpen(false)} /> : null}
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="st-top">
          <button
            type="button"
            className="st-icon-btn st-only-small"
            aria-label="Open the menu"
            aria-expanded={open}
            aria-controls="studio-side"
            onClick={() => setOpen(true)}
          >
            <Icon name="menu" size={20} />
          </button>
          <p className="min-w-0 flex-1 truncate font-medium">{here.label}</p>
          <Link
            href="/studio/health"
            className="hover:underline"
            title={platform.checkedAt ? `Checked ${when(platform.checkedAt)}` : undefined}
          >
            <Pill tone={state.tone}>{state.label}</Pill>
          </Link>
        </div>
        <main id="studio-main" tabIndex={-1} key={path} className="st-page outline-none">
          {children}
        </main>
      </div>
    </div>
  );
}

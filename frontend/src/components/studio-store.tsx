"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import { fetchHealth, fetchReadiness } from "../lib/api/health";
import {
  getExecutionState,
  getTenantMonitor,
  monitorPath,
  type TenantMonitor,
} from "../lib/api/studio";
import {
  looksUnknown,
  parseSaved,
  remember,
  type Platform,
  type Saved,
} from "../lib/api/studio-view";
import { apiBaseUrl } from "../lib/config";

export type Snapshot = { data: TenantMonitor; readAt: number };
export type SessionAction = { at: number; text: string; tenant: string | null };

type Studio = {
  userId: string;
  /** workspaces opened or created in this browser */
  saved: Saved[];
  save: (id: string, change?: Partial<Saved>) => void;
  forget: (id: string) => void;
  /** what was read in this tab, by workspace id. Memory only. */
  snapshots: Record<string, Snapshot>;
  monitors: Record<string, TenantMonitor>;
  /** Reads one workspace. The server writes an audit row for each read, so nothing reads on a timer. */
  read: (id: string) => Promise<void>;
  platform: Platform;
  refreshPlatform: () => Promise<void>;
  /** staff actions the server confirmed in this tab */
  actions: SessionAction[];
  log: (text: string, tenant: string | null) => void;
  /** the workspace opened last in this tab */
  current: string | null;
  setCurrent: (id: string | null) => void;
};

const Context = createContext<Studio | null>(null);

export function useStudio(): Studio {
  const studio = useContext(Context);
  if (!studio) throw new Error("useStudio is used outside StudioProvider");
  return studio;
}

// Only ids, times and the last status set here; kept per staff account so another account never sees the list.
const key = (userId: string) => `nexoro.studio.workspaces.${userId}`;

function load(userId: string): Saved[] | null {
  try {
    return parseSaved(window.localStorage.getItem(key(userId)));
  } catch {
    return null; // storage blocked: the list lasts as long as the page
  }
}

const PLATFORM_SECONDS = 60;
const UNCHECKED: Platform = {
  checkedAt: null,
  api: null,
  version: null,
  checks: null,
  stopped: null,
};

export function StudioProvider({ userId, children }: { userId: string; children: ReactNode }) {
  const [saved, setSaved] = useState<Saved[]>(() => load(userId) ?? []);
  const [snapshots, setSnapshots] = useState<Record<string, Snapshot>>({});
  const [platform, setPlatform] = useState<Platform>(UNCHECKED);
  const [actions, setActions] = useState<SessionAction[]>([]);
  const [current, setCurrent] = useState<string | null>(null);

  const change = useCallback(
    (edit: (list: Saved[]) => Saved[]) =>
      setSaved((shown) => {
        const next = edit(load(userId) ?? shown); // from storage, so two tabs do not undo each other
        try {
          window.localStorage.setItem(key(userId), JSON.stringify(next));
        } catch {
          // see load()
        }
        return next;
      }),
    [userId],
  );
  const save = useCallback(
    (id: string, fields?: Partial<Saved>) =>
      change((list) => remember(list, id, Date.now(), fields)),
    [change],
  );
  const forget = useCallback(
    (id: string) => {
      change((list) => list.filter((s) => s.id !== id));
      setSnapshots((all) => Object.fromEntries(Object.entries(all).filter(([k]) => k !== id)));
      setCurrent((c) => (c === id ? null : c));
    },
    [change],
  );

  const read = useCallback(
    async (id: string) => {
      const path = monitorPath(id, "100");
      if (path === "") throw new Error("A workspace id is a UUID, like 0a1b2c3d-….");
      const data = await getTenantMonitor(path);
      setSnapshots((all) => ({ ...all, [id]: { data, readAt: Date.now() } }));
      if (!looksUnknown(data)) save(id);
    },
    [save],
  );

  const refreshPlatform = useCallback(async () => {
    const [health, ready, execution] = await Promise.allSettled([
      fetchHealth(apiBaseUrl),
      fetchReadiness(apiBaseUrl),
      getExecutionState(),
    ]);
    setPlatform({
      checkedAt: Date.now(),
      api: health.status === "fulfilled",
      version: health.status === "fulfilled" ? health.value.version : null,
      checks: ready.status === "fulfilled" ? ready.value.checks : null,
      stopped: execution.status === "fulfilled" ? execution.value.stopped : null,
    });
  }, []);
  useEffect(() => {
    void Promise.resolve().then(refreshPlatform);
    const timer = setInterval(() => {
      if (!document.hidden) void refreshPlatform();
    }, PLATFORM_SECONDS * 1000);
    return () => clearInterval(timer);
  }, [refreshPlatform]);

  const log = useCallback(
    (text: string, tenant: string | null) =>
      setActions((list) => [{ at: Date.now(), text, tenant }, ...list]),
    [],
  );

  const value = useMemo<Studio>(
    () => ({
      userId,
      saved,
      save,
      forget,
      snapshots,
      monitors: Object.fromEntries(Object.entries(snapshots).map(([id, s]) => [id, s.data])),
      read,
      platform,
      refreshPlatform,
      actions,
      log,
      current,
      setCurrent,
    }),
    [
      userId,
      saved,
      save,
      forget,
      snapshots,
      read,
      platform,
      refreshPlatform,
      actions,
      log,
      current,
    ],
  );
  return <Context value={value}>{children}</Context>;
}

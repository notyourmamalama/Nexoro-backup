"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";

import { Icon } from "@/components/icon";
import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import { plainTitle, STATUS_LABEL } from "@/lib/api/task-view";
import { listTaskPage, type Task } from "@/lib/api/tasks";

type Hit = { key: string; label: string; kind: string; href: string };

/** One box to reach any page, agent or task. Tasks are searched on the server, so old ones are found too. */
export function CommandSearch({ pages }: { pages: (readonly [path: string, label: string])[] }) {
  const { tenantId, agents } = useOffice();
  const { explain } = useGuard();
  const router = useRouter();
  const dialog = useRef<HTMLDialogElement>(null);
  const [text, setText] = useState("");
  const [at, setAt] = useState(0);
  const [found, setFound] = useState<{ q: string; tasks: Task[]; error: string | null }>({
    q: "",
    tasks: [],
    error: null,
  });
  const q = text.trim();

  useEffect(() => {
    const open = (e: globalThis.KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        // another dialog (an agent's panel) already has the keyboard
        if (!document.querySelector("dialog[open]")) dialog.current?.showModal();
      }
    };
    window.addEventListener("keydown", open);
    return () => window.removeEventListener("keydown", open);
  }, []);

  useEffect(() => {
    if (!q) return;
    let off = false;
    const timer = setTimeout(() => {
      listTaskPage(tenantId, { q })
        .then((tasks) => !off && setFound({ q, tasks: tasks.slice(0, 6), error: null }))
        .catch((e: unknown) => {
          const error = explain(e, "Tasks could not be searched.");
          if (!off) setFound({ q, tasks: [], error });
        });
    }, 250);
    return () => {
      off = true;
      clearTimeout(timer);
    };
  }, [q, tenantId, explain]);

  const has = (s: string) => s.toLowerCase().includes(q.toLowerCase());
  const root = `/app/${tenantId}`;
  const hits: Hit[] = [
    ...(agents.state === "ok" ? agents.data : [])
      .filter((a) => has(a.name))
      .map((a) => ({
        key: a.id,
        label: a.name,
        kind: a.coordinator ? "Lead Agent" : "Specialist",
        href: `${root}/team/${a.id}`,
      })),
    ...pages
      .filter(([, label]) => has(label))
      .map(([path, label]) => ({ key: path, label, kind: "Page", href: `${root}${path}` })),
    ...(q && found.q === q ? found.tasks : []).map((t) => ({
      key: t.id,
      label: plainTitle(t.title),
      kind: STATUS_LABEL[t.status],
      href: `${root}/tasks/${t.id}`,
    })),
  ];
  const here = Math.min(at, hits.length - 1);

  function go(hit: Hit | undefined) {
    if (!hit) return;
    dialog.current?.close();
    router.push(hit.href);
  }
  function keys(e: KeyboardEvent) {
    if (e.key === "Enter") go(hits[here]);
    else if (e.key === "ArrowDown") setAt(Math.min(here + 1, hits.length - 1));
    else if (e.key === "ArrowUp") setAt(Math.max(here - 1, 0));
    else return;
    e.preventDefault();
  }

  return (
    <>
      <button
        type="button"
        onClick={() => dialog.current?.showModal()}
        aria-label="Search agents, tasks and pages"
        className="flex h-10 cursor-pointer items-center gap-2 rounded-xl px-2.5 text-sm text-(--muted) transition-colors hover:text-(--ink) sm:w-full sm:max-w-sm sm:border sm:border-(--line) sm:bg-(--surface)/60 sm:px-3"
      >
        <Icon name="search" className="size-4.5" />
        <span className="hidden sm:block">Search or jump to…</span>
        <kbd className="ml-auto hidden font-sans text-xs lg:block">Ctrl K</kbd>
      </button>

      <dialog
        ref={dialog}
        aria-label="Search"
        onClose={() => {
          setText("");
          setAt(0);
        }}
        onClick={(e) => e.target === e.currentTarget && e.currentTarget.close()}
        className="mx-auto mt-[12vh] w-[min(36rem,calc(100vw-2rem))] overflow-hidden rounded-2xl border border-(--line) bg-(--surface) shadow-(--lift)"
      >
        <input
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setAt(0);
          }}
          onKeyDown={keys}
          maxLength={200}
          placeholder="Find an agent, a task or a page"
          aria-label="Find an agent, a task or a page"
          role="combobox"
          aria-expanded
          aria-controls="search-hits"
          aria-activedescendant={hits[here] ? `hit-${here}` : undefined}
          className="w-full border-b border-(--line) bg-transparent px-5 py-4 text-base outline-none"
        />
        <ul
          id="search-hits"
          role="listbox"
          aria-label="Results"
          className="max-h-80 overflow-y-auto p-2"
        >
          {hits.map((h, i) => (
            <li
              key={h.key}
              id={`hit-${i}`}
              role="option"
              aria-selected={i === here}
              onClick={() => go(h)}
              onMouseMove={() => setAt(i)}
              ref={(el) => {
                if (i === here) el?.scrollIntoView({ block: "nearest" });
              }}
              className={`flex cursor-pointer justify-between gap-4 rounded-lg px-3 py-2 text-sm ${i === here ? "bg-(--accent-soft)" : ""}`}
            >
              <span className="truncate">{h.label}</span>
              <span className="shrink-0 text-(--muted)">{h.kind}</span>
            </li>
          ))}
        </ul>
        <p role="status" className="px-5 pb-4 text-sm text-(--muted) empty:hidden">
          {q && found.q !== q
            ? "Searching tasks…"
            : q && found.error
              ? found.error
              : hits.length === 0
                ? "Nothing matches that."
                : null}
        </p>
      </dialog>
    </>
  );
}

"use client";

import { useEffect, useState, type FormEvent, type ReactNode } from "react";

import { isId } from "../lib/api/studio";
import { looksUnknown, serverSaid } from "../lib/api/studio-view";
import { useStudio, type Snapshot } from "./studio-store";
import { count, Field, Icon, Note, Panel, Skeleton, when } from "./studio-ui";
import { useGuard } from "./use-guard";

/** Reads a workspace by hand, with its own busy and failure state. */
export function useRead() {
  const { read } = useStudio();
  const { explain } = useGuard();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const run = async (ids: string[]): Promise<boolean> => {
    setBusy(true);
    setProblem(null);
    try {
      for (const id of ids) await read(id); // one at a time: each is an audited database read
      return true;
    } catch (error) {
      setProblem(serverSaid(error) ?? explain(error, "Could not read the workspace."));
      return false;
    } finally {
      setBusy(false);
    }
  };
  return { busy, problem, run };
}

/** Open a workspace from its id: the only way in for one this browser has not seen. */
export function OpenById({ onOpen }: { onOpen: (id: string) => void }) {
  const [problem, setProblem] = useState(false);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const id = String(new FormData(event.currentTarget).get("id") ?? "")
      .trim()
      .toLowerCase();
    setProblem(!isId(id));
    if (isId(id)) onOpen(id);
  }
  return (
    <form onSubmit={submit} className="flex max-w-xl flex-wrap items-end gap-2">
      <div className="min-w-[240px] flex-1">
        <Field label="Open a workspace by its id">
          <input
            name="id"
            required
            autoComplete="off"
            spellCheck={false}
            placeholder="0a1b2c3d-0000-4000-8000-0123456789ab"
            aria-invalid={problem}
            className="st-input st-id"
          />
        </Field>
      </div>
      <button type="submit" className="st-btn">
        Open
      </button>
      {problem ? (
        <p role="alert" className="st-small w-full text-(--bad)">
          That is not a workspace id. It is a UUID of 36 characters.
        </p>
      ) : null}
    </form>
  );
}

/** Choose a saved workspace, read it once, then show the content for it. */
export function WithWorkspace({
  children,
}: {
  children: (tenant: string, snapshot: Snapshot) => ReactNode;
}) {
  const { saved, names, current, setCurrent } = useStudio();
  const label = (id: string) => (names[id] ? `${names[id]} (${id.slice(0, 8)})` : id);
  const tenant = current ?? saved[0]?.id ?? null;
  return (
    <>
      <div className="flex flex-wrap items-end gap-x-6 gap-y-3">
        {saved.length > 0 ? (
          <Field label="Workspace">
            <select
              className="st-input st-id min-w-[300px]"
              value={tenant ?? ""}
              onChange={(e) => setCurrent(e.target.value)}
            >
              {tenant && !saved.some((s) => s.id === tenant) ? (
                <option value={tenant}>{label(tenant)}</option>
              ) : null}
              {saved.map((s) => (
                <option key={s.id} value={s.id}>
                  {label(s.id)}
                </option>
              ))}
            </select>
          </Field>
        ) : null}
        <OpenById onOpen={setCurrent} />
      </div>
      {tenant ? (
        <Workspace key={tenant} tenant={tenant}>
          {(snapshot) => children(tenant, snapshot)}
        </Workspace>
      ) : (
        <Note>
          Choose a workspace first. Studio remembers the ones you open or create in this browser.
        </Note>
      )}
    </>
  );
}

/** One workspace's data, read when first needed in this tab and again only on request. */
export function Workspace({
  tenant,
  children,
}: {
  tenant: string;
  children: (snapshot: Snapshot) => ReactNode;
}) {
  const { snapshots } = useStudio();
  const { busy, problem, run } = useRead();
  const snapshot = snapshots[tenant];
  const missing = snapshot === undefined;
  useEffect(() => {
    if (missing) void Promise.resolve().then(() => run([tenant]));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per workspace: a failed read waits for the button
  }, [tenant]);

  const again = (
    <button
      type="button"
      className="st-btn"
      data-small
      disabled={busy}
      onClick={() => void run([tenant])}
    >
      <Icon name="refresh" size={14} />
      {busy ? "Reading…" : "Read again"}
    </button>
  );
  if (!snapshot)
    return problem ? (
      <div className="flex flex-col items-start gap-3">
        <Note tone="bad">{problem}</Note>
        {again}
      </div>
    ) : (
      <Panel title="Workspace">
        <Skeleton />
      </Panel>
    );
  return (
    <>
      <div className="st-muted st-small flex flex-wrap items-center gap-3">
        {again}
        <span>Read {when(snapshot.readAt)}. Each read is recorded in the audit log.</span>
      </div>
      {problem ? <Note tone="bad">{problem}</Note> : null}
      {looksUnknown(snapshot.data) ? (
        <Note tone="warn">
          This workspace has no agents and no tasks. Every client has a Lead Agent from the start,
          so check the id: the server answers the same way for a workspace that does not exist. It
          was not added to your list.
        </Note>
      ) : null}
      {children(snapshot)}
    </>
  );
}

/** Which workspaces the figures on a page cover, and the button that reads the rest. */
export function Coverage() {
  const { saved, snapshots } = useStudio();
  const { busy, problem, run } = useRead();
  if (saved.length === 0)
    return (
      <Note>
        No workspace has been opened in this browser yet. Open or create one under Client
        Workspaces.
      </Note>
    );
  const read = saved.filter((s) => snapshots[s.id]).length;
  return (
    <div className="flex flex-col gap-3">
      <div className="st-note flex flex-wrap items-center justify-between gap-3">
        <span>
          {read === 0
            ? "No saved workspace has been read in this tab yet."
            : `Figures cover ${count(read)} of ${count(saved.length)} saved ${saved.length === 1 ? "workspace" : "workspaces"}, not the whole platform.`}{" "}
          <span className="st-muted">Each read is recorded in the audit log.</span>
        </span>
        <button
          type="button"
          className="st-btn"
          data-small
          disabled={busy}
          onClick={() => void run(saved.map((s) => s.id))}
        >
          <Icon name="refresh" size={14} />
          {busy ? "Reading…" : `Read ${saved.length === 1 ? "it" : `all ${count(saved.length)}`}`}
        </button>
      </div>
      {problem ? <Note tone="bad">{problem}</Note> : null}
    </div>
  );
}

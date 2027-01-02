"use client";

import { useState } from "react";

import { useOffice } from "@/components/office-provider";
import { useGuard } from "@/components/use-guard";
import { chooseKinds, type Kind } from "@/lib/api/notices";

const KINDS: [Kind, string][] = [
  ["ready", "Results that are ready"],
  ["failed", "Requests that failed"],
];

/** What the bell shows this person in this workspace. A box changes only when the server has saved it. */
export function NoticeChoices() {
  const { tenantId, marks, setMarks } = useOffice();
  const { explain } = useGuard();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function choose(kind: Kind, on: boolean) {
    if (!marks) return;
    setBusy(true);
    setError(null);
    try {
      const others = marks.off.filter((k) => k !== kind);
      setMarks(await chooseKinds(tenantId, on ? others : [...others, kind]));
    } catch (e) {
      setError(explain(e, "Could not save your choice."));
    }
    setBusy(false);
  }

  return (
    <section aria-labelledby="notices-title">
      <h2 id="notices-title" className="mb-1 font-medium">
        Notifications
      </h2>
      <p className="mb-3 text-sm text-(--muted)">
        What the bell shows you in this workspace. Waiting approvals are always shown.
      </p>
      {marks ? (
        <ul className="text-sm">
          {KINDS.map(([kind, label]) => (
            <li key={kind}>
              <label className="flex min-h-10 w-fit cursor-pointer items-center gap-3">
                <input
                  type="checkbox"
                  checked={!marks.off.includes(kind)}
                  disabled={busy}
                  onChange={(e) => void choose(kind, e.target.checked)}
                  className="size-4 accent-(--accent)"
                />
                {label}
              </label>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm text-(--muted)">Your choices cannot be shown right now.</p>
      )}
      <p role="alert" className="text-sm text-red-700">
        {error}
      </p>
    </section>
  );
}

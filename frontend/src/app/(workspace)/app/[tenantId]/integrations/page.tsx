"use client";

import { useParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import type { Part } from "@/components/dashboard-view";
import {
  IntegrationsView,
  lastRevoked,
  recordedAccess,
  refreshRefused,
  type AccessAttempt,
  type Failure,
  type IntegrationConnection,
  type IntegrationConnector,
  type Integrations,
  type Revocation,
  type Viewer,
} from "@/components/integrations-view";
import { useGuard } from "@/components/use-guard";
import { apiFetch } from "@/lib/api/client";
import { getMe } from "@/lib/api/nexoro";
import { PENDING_TENANT } from "@/lib/api/oauth";

function Page() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { explain } = useGuard();
  const [data, setData] = useState<Part<Integrations>>({ state: "loading" });
  const [viewer, setViewer] = useState<Viewer>({ userId: "", role: null });
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [rev, setRev] = useState(0); // bumped after every change, successful or not, to re-read
  const base = `/api/v1/client/tenants/${encodeURIComponent(tenantId)}`;

  useEffect(() => {
    let off = false;
    Promise.all([
      apiFetch<IntegrationConnector[]>(`${base}/connectors`),
      // shortcut: one page of 200 including revoked rows; page through when a workspace nears that.
      apiFetch<IntegrationConnection[]>(`${base}/connections?limit=200`),
      getMe(),
    ])
      .then(async ([connectors, connections, me]) => {
        const revocations = Object.fromEntries(
          await Promise.all(
            lastRevoked(connections).map(async (c) => {
              type Event = { event_type: string; detail: { provider_revocation?: Revocation } };
              // not knowing is not a confirmation
              const events = await apiFetch<Event[]>(`${base}/connections/${c.id}/events`).catch(
                () => [] as Event[],
              );
              const found = events.find((e) => e.event_type === "revoked");
              return [c.connector_id, found?.detail.provider_revocation ?? "unconfirmed"] as const;
            }),
          ),
        );
        const access: NonNullable<Integrations["access"]> = {};
        await Promise.all(
          connections
            .filter((c) => c.auth_type === "oauth2" && c.status === "active")
            .map(async (c) => {
              try {
                const calls = await apiFetch<AccessAttempt[]>(
                  `${base}/tool-executions?connection_id=${c.id}&limit=100`,
                );
                if (refreshRefused(calls, c.updated_at)) access[c.id] = "refused";
              } catch {
                access[c.id] = "unchecked"; // never call it working when we could not look
              }
              access[c.id] = recordedAccess(c.needs_reauthorisation, access[c.id]);
            }),
        );
        if (off) return;
        const role = me.memberships.find((m) => m.tenant_id === tenantId)?.role ?? null;
        setViewer({ userId: me.user_id, role });
        setData({ state: "ok", data: { connectors, connections, revocations, access } });
      })
      .catch((e: unknown) => {
        const message = explain(e, "Could not load your integrations.");
        if (!off && message) setData({ state: "error", message });
      });
    return () => {
      off = true;
    };
  }, [base, tenantId, explain, rev]);

  async function act(target: string, path: string, body: unknown, fallback: string) {
    setBusy(true);
    setFailure(null);
    try {
      await apiFetch(`${base}${path}`, { method: "POST", body });
    } catch (e) {
      const message = explain(e, fallback);
      if (message) setFailure({ target, message: `${fallback} ${message}` });
    } finally {
      setRev((n) => n + 1);
      setBusy(false);
    }
  }

  async function authorize(connector: IntegrationConnector, c?: IntegrationConnection) {
    const target = c?.id ?? connector.id;
    setBusy(true);
    setFailure(null);
    try {
      const { authorization_url } = await apiFetch<{ authorization_url: string }>(
        `${base}/connections/oauth/start`,
        {
          method: "POST",
          body: {
            connector_id: connector.id,
            label: connector.name,
            scopes: Object.keys(connector.scopes),
            ...(c ? { connection_id: c.id } : {}),
          },
        },
      );
      window.sessionStorage.setItem(PENDING_TENANT, tenantId);
      window.location.assign(authorization_url);
    } catch (e) {
      const message = explain(e, "Could not start the sign-in.");
      if (message) setFailure({ target, message: `Could not start the sign-in. ${message}` });
      setRev((n) => n + 1);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-8 px-4 py-10">
      <header className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">Integrations</h1>
        <p className="text-sm text-neutral-600 dark:text-neutral-400">
          Accounts your team may use. The status is what Nexoro has recorded.
        </p>
      </header>
      <IntegrationsView
        data={data}
        viewer={viewer}
        busy={busy}
        failure={failure}
        onConnect={(connector, key) =>
          void act(
            connector.id,
            "/connections/api-key",
            { connector_id: connector.id, label: connector.name, api_key: key },
            "Could not connect.",
          )
        }
        onReconnect={(c, key) =>
          void act(c.id, `/connections/${c.id}/reconnect`, { api_key: key }, "Could not reconnect.")
        }
        onAuthorize={(connector, c) => void authorize(connector, c)}
        onDisconnect={(c) =>
          void act(c.id, `/connections/${c.id}/revoke`, undefined, "Could not disconnect.")
        }
      />
    </main>
  );
}

export default function IntegrationsPage() {
  return (
    <Suspense fallback={<p className="p-8 text-neutral-500">Loading…</p>}>
      <Page />
    </Suspense>
  );
}

import { createElement, type ComponentProps } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import {
  IntegrationsView,
  connectionState,
  lastRevoked,
  refreshRefused,
  type IntegrationConnection,
  type IntegrationConnector,
  recordedAccess,
} from "./integrations-view";

const connector = (over: Partial<IntegrationConnector> = {}): IntegrationConnector => ({
  id: "mockchat",
  name: "Mock messaging",
  description: "Test only",
  configured: true,
  auth_type: "api_key",
  scopes: { "mock.read": "Read mock messages" },
  ...over,
});
const connection = (over: Partial<IntegrationConnection> = {}): IntegrationConnection => ({
  id: "c1",
  connector_id: "mockchat",
  label: "Mock messaging",
  status: "active",
  scopes: [],
  auth_type: "api_key",
  owner_id: "u1",
  expires_at: null,
  updated_at: "2026-12-05T10:00:00Z",
  ...over,
});
type Props = ComponentProps<typeof IntegrationsView>;
const render = (
  connections: IntegrationConnection[],
  over: Partial<Props> = {},
  connectors = [connector()],
) =>
  renderToStaticMarkup(
    createElement(IntegrationsView, {
      data: { state: "ok", data: { connectors, connections, revocations: {} } },
      viewer: { userId: "u1", role: "owner" },
      busy: false,
      failure: null,
      onConnect: () => {},
      onReconnect: () => {},
      onDisconnect: () => {},
      onAuthorize: () => {},
      ...over,
    }),
  ).replaceAll("<!-- -->", "");

describe("integrations", () => {
  it("treats only a live connection as usable", () => {
    const now = Date.parse("2026-12-05T12:00:00Z");
    const state = (status: "active" | "expired" | "revoked", expires_at: string | null = null) =>
      connectionState({ status, expires_at }, now);
    expect(state("active")).toBe("connected");
    expect(state("active", "2026-12-05T11:59:59Z")).toBe("needs_reconnect");
    expect(state("expired")).toBe("needs_reconnect");
    expect(state("revoked")).toBe("disconnected");
  });

  it("offers an owner Connect when disconnected, with a hidden key field", () => {
    const html = render([]);
    expect(html).toContain("Not connected");
    expect(html).toContain('type="password"');
    expect(html).toContain(">Connect</button>");
    expect(html).not.toContain("Yes, disconnect");
  });

  it("shows Connected with Disconnect and no key field", () => {
    const html = render([connection()]);
    expect(html).toContain("Connected");
    expect(html).toContain("Yes, disconnect Mock messaging");
    expect(html).not.toContain('type="password"');
  });

  it("offers Reconnect for an expired connection and does not call it connected", () => {
    const html = render([connection({ status: "expired" })]);
    expect(html).toContain("Needs reconnecting");
    expect(html).toContain(">Reconnect</button>");
    expect(html).not.toContain(">Connected");
  });

  it("shows a revoked connection as disconnected", () => {
    const html = render([connection({ status: "revoked" })]);
    expect(html).toContain("Not connected");
    expect(html).not.toContain("Yes, disconnect");
  });

  it("gives a non-owner no key field, and no disconnect for someone else's connection", () => {
    const viewer = { userId: "u2", role: "member" as const };
    expect(render([], { viewer })).not.toContain('type="password"');
    expect(render([connection()], { viewer })).not.toContain("Yes, disconnect");
    expect(render([connection({ status: "expired" })], { viewer })).not.toContain(
      'type="password"',
    );
  });

  it("does not offer a form it cannot complete", () => {
    for (const c of [connector({ id: "slack" }), connector({ configured: false })])
      expect(render([], {}, [c])).not.toContain('type="password"');
  });

  const gmail = connector({ id: "gmail", name: "Gmail", auth_type: "oauth2" });
  const mail = (over: Partial<IntegrationConnection> = {}) =>
    connection({ connector_id: "gmail", auth_type: "oauth2", ...over });

  it("offers sign-in for an OAuth account, saying what it allows, with no key field", () => {
    const html = render([], {}, [gmail]);
    expect(html).toContain(">Connect</button>");
    expect(html).toContain("Read mock messages");
    expect(html).not.toContain('type="password"');
    expect(render([], { viewer: { userId: "u2", role: "viewer" } }, [gmail])).not.toContain(
      "</button>",
    );
  });

  it("offers an OAuth reconnect to the creator or an owner only", () => {
    const expired = [mail({ status: "expired" })];
    expect(render(expired, {}, [gmail])).toContain(">Reconnect</button>");
    const other = render(expired, { viewer: { userId: "u2", role: "member" } }, [gmail]);
    expect(other).not.toContain(">Reconnect</button>");
  });

  it("asks for reauthorisation when a refresh was refused, without calling it connected", () => {
    const refused = (c: IntegrationConnection, over: Partial<Props> = {}) =>
      render(
        [c],
        {
          data: {
            state: "ok",
            data: {
              connectors: [gmail],
              connections: [c],
              revocations: {},
              access: { [c.id]: "refused" },
            },
          },
          ...over,
        },
        [gmail],
      );
    const html = refused(mail());
    expect(html).toContain("Reauthorisation required");
    expect(html).toContain(">Reconnect</button>");
    expect(html).not.toContain(">Connected");
    const other = refused(mail(), { viewer: { userId: "u2", role: "member" } });
    expect(other).toContain("Reauthorisation required");
    expect(other).not.toContain(">Reconnect</button>");
  });

  it("offers an OAuth reconnect when the recorded expiry time has passed", () => {
    const html = render([mail({ expires_at: "2020-01-01T00:00:00Z" })], {}, [gmail]);
    expect(html).toContain("Needs reconnecting");
    expect(html).toContain(">Reconnect</button>");
    expect(html).not.toContain(">Connected");
  });

  it("reads a refusal only while nothing newer succeeded or replaced the sign-in", () => {
    const call = (error_code: string | null, created_at: string) => ({
      status: error_code ? "failed" : "succeeded",
      error_code,
      created_at,
    });
    const refusal = call("refresh_refused", "2026-12-05T11:00:00Z");
    const before = "2026-12-05T10:00:00Z";
    expect(refreshRefused([refusal], before)).toBe(true);
    expect(refreshRefused([call("not_granted", "2026-12-05T11:30:00Z"), refusal], before)).toBe(
      true,
    );
    expect(refreshRefused([call(null, "2026-12-05T11:30:00Z"), refusal], before)).toBe(false);
    expect(refreshRefused([refusal], "2026-12-05T11:30:00Z")).toBe(false);
    expect(refreshRefused([call("provider_unavailable", before)], before)).toBe(false);
  });

  it("says confirmed only when the provider confirmed", () => {
    const note = (outcome: "confirmed" | "unconfirmed" | "shared", c = gmail) =>
      render([], {
        data: {
          state: "ok",
          data: { connectors: [c], connections: [], revocations: { [c.id]: outcome } },
        },
      });
    expect(note("confirmed")).toContain("confirmed that access was revoked");
    expect(note("unconfirmed")).toContain("did not confirm revocation");
    expect(note("shared")).toContain("another connection here may use the same account");
    expect(note("shared")).not.toContain("confirmed that access");
    expect(note("unconfirmed")).not.toContain("confirmed that access");
    expect(note("unconfirmed", connector())).toContain("The key itself was not revoked");
  });

  it("reads the outcome of the latest disconnection per connector", () => {
    const rows = [
      mail({ id: "old", status: "revoked", updated_at: "2026-12-01T00:00:00Z" }),
      mail({ id: "new", status: "revoked" }),
      mail({ id: "live" }),
    ];
    expect(lastRevoked(rows).map((c) => c.id)).toEqual(["new"]);
  });

  it("shows a failed action beside the integration it belongs to", () => {
    const failure = { target: "c1", message: "Could not disconnect." };
    const html = render([connection()], { failure });
    expect(html).toContain("Could not disconnect.");
    expect(html).toContain("Connected");
  });

  it("disables actions while one is running", () => {
    expect(render([connection()], { busy: true })).toContain('disabled=""');
  });

  it("has empty, loading and error states", () => {
    expect(render([], {}, [])).toContain("No integrations are available yet.");
    expect(render([], { data: { state: "loading" } })).toContain("Loading…");
    const failed = render([], { data: { state: "error", message: "Could not load." } });
    expect(failed).toContain("Could not load.");
    expect(failed).not.toContain("Not connected");
  });
});

describe("a refused renewal recorded by the server", () => {
  it("needs reauthorisation, and an unreadable record is never shown as working", () => {
    expect(recordedAccess(true, undefined)).toBe("refused");
    expect(recordedAccess(null, undefined)).toBe("unchecked");
    expect(recordedAccess(null, "refused")).toBe("refused");
    expect(recordedAccess(false, undefined)).toBeUndefined();
    expect(recordedAccess(false, "refused")).toBe("refused");
    expect(recordedAccess(undefined, undefined)).toBeUndefined();
  });
});

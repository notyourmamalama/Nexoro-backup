import { describe, expect, it } from "vitest";

import { ApiError } from "./client";
import {
  accessChange,
  type ClientRow,
  everyWorkspace,
  matchingClients,
  monitorPath,
  newEntitlements,
  newClient,
  newConnection,
  newMailbox,
  newSpecialist,
  newVersion,
  skillChange,
  stopRequest,
  studioAccess,
} from "./studio";

describe("searching all clients", () => {
  const rows: ClientRow[] = Array.from({ length: 205 }, (_, i) => ({
    id: `id-${i}`,
    name: i === 204 ? "Salon Ärmel" : null,
    status: "active",
    created_at: "2027-01-01T00:00:00Z",
  }));

  it("reads every page, without doubles when a client is added meanwhile", async () => {
    const asked: number[] = [];
    const list = await everyWorkspace("all", async (_status, limit, offset) => {
      asked.push(offset);
      const now = offset ? [{ ...rows[0], id: "new" }, ...rows] : rows;
      return { active: 205, suspended: 0, tenants: now.slice(offset, offset + limit) };
    });
    expect(asked).toEqual([0, 100, 200]);
    expect(list.tenants).toHaveLength(205);
    expect(matchingClients(list.tenants, " ärm").map((r) => r.id)).toEqual(["id-204"]);
  });

  it("finds by part of the id, and a failed page is not a shorter list", async () => {
    expect(matchingClients(rows, "ID-20")).toHaveLength(6);
    await expect(
      everyWorkspace("all", async (_s, limit, offset) => {
        if (offset) throw new ApiError(503, "no");
        return { active: 205, suspended: 0, tenants: rows.slice(0, limit) };
      }),
    ).rejects.toThrow();
  });
});

describe("studioAccess", () => {
  it("opens the shell only for an answer that says staff", () => {
    expect(studioAccess({ user_id: "u", is_platform_admin: true })).toEqual({ kind: "staff" });
  });

  it("shows a refusal for the server's 403 or an answer without the staff flag", () => {
    expect(studioAccess(new ApiError(403, "no"))).toEqual({ kind: "refused" });
    expect(studioAccess({ user_id: "u", is_platform_admin: false })).toEqual({ kind: "refused" });
    expect(studioAccess({ user_id: "u" })).toEqual({ kind: "refused" });
    expect(studioAccess(null)).toEqual({ kind: "refused" });
  });

  it("shows nothing of Studio when the check itself failed", () => {
    expect(studioAccess(new ApiError(503, "down"))).toEqual({ kind: "error" });
    expect(studioAccess(new TypeError("network"))).toEqual({ kind: "error" });
  });
});

describe("newClient", () => {
  const owner = "0A1B2C3D-0000-4000-8000-0123456789AB";

  it("builds the request body, with no limit as null", () => {
    expect(newClient(" Acme ", ` ${owner} `, "suspended", " ")).toEqual({
      name: "Acme",
      owner_user_id: owner.toLowerCase(),
      status: "suspended",
      token_limit: null,
    });
    expect(newClient("Acme", owner, "active", "5000")).toMatchObject({ token_limit: 5000 });
  });

  it("treats an address as an invitation: trimmed, lower-cased, the invite body", () => {
    expect(newClient("Acme", " Owner@Client.Example ", "active", "")).toEqual({
      name: "Acme",
      email: "owner@client.example",
      status: "active",
      token_limit: null,
    });
  });

  it("explains what is wrong instead of sending it", () => {
    for (const bad of [
      newClient(" ", owner, "active", ""),
      newClient("x".repeat(81), owner, "active", ""),
      newClient("Acme", "x", "active", ""),
      newClient("Acme", "a b@c.example", "active", ""),
      newClient("Acme", "a@b", "active", ""),
      newClient("Acme", owner, "gone", ""),
      newClient("Acme", owner, "active", "0"),
      newClient("Acme", owner, "active", "1.5"),
      newClient("Acme", owner, "active", "abc"),
    ])
      expect(typeof bad).toBe("string");
  });
});

describe("stopRequest", () => {
  const tenant = "0A1B2C3D-0000-4000-8000-0123456789AB";
  const agent = "1A1B2C3D-0000-4000-8000-0123456789AC";

  it("builds the stop and resume of everything, one client or one agent, with the reason", () => {
    expect(stopRequest("all", "", "", true, " incident ")).toEqual({
      path: "/api/v1/admin/execution/stop",
      body: { stopped: true, reason: "incident" },
    });
    expect(stopRequest("tenant", ` ${tenant} `, "", true, "abuse")).toEqual({
      path: `/api/v1/admin/tenants/${tenant.toLowerCase()}/status`,
      body: { status: "suspended", reason: "abuse" },
    });
    expect(stopRequest("tenant", tenant, "", false, "cleared")).toMatchObject({
      body: { status: "active" },
    });
    expect(stopRequest("agent", tenant, agent, false, "fixed")).toEqual({
      path: `/api/v1/admin/tenants/${tenant.toLowerCase()}/agents/${agent.toLowerCase()}/stop`,
      body: { stopped: false, reason: "fixed" },
    });
  });

  it("explains what is wrong instead of sending it", () => {
    for (const bad of [
      stopRequest("all", "", "", true, "  "),
      stopRequest("all", "", "", true, "x".repeat(501)),
      stopRequest("tenant", "nope", "", true, "r"),
      stopRequest("agent", tenant, "nope", true, "r"),
    ]) {
      expect(typeof bad).toBe("string");
    }
  });
});

describe("newSpecialist", () => {
  const tenant = "0A1B2C3D-0000-4000-8000-0123456789AB";

  it("builds the request under the client with trimmed text and no Lead named", () => {
    expect(
      newSpecialist(` ${tenant} `, " Researcher ", "", " Look it up. ", "boss", " r "),
    ).toEqual({
      path: `/api/v1/admin/tenants/${tenant.toLowerCase()}/agents`,
      body: {
        name: "Researcher",
        description: "",
        instructions: "Look it up.",
        tier: "boss",
        role: "r",
      },
    });
  });

  it("says why it cannot be sent", () => {
    expect(newSpecialist("nope", "a", "", "b", "worker", "")).toMatch(/UUID/);
    expect(newSpecialist(tenant, " ", "", "b", "worker", "")).toMatch(/name/);
    expect(newSpecialist(tenant, "a", "", " ", "worker", "")).toMatch(/instructions/);
    expect(newSpecialist(tenant, "a", "x".repeat(1001), "b", "worker", "")).toMatch(/description/);
    expect(newSpecialist(tenant, "a", "", "b", "huge", "")).toMatch(/tier/);
  });
});

describe("newVersion", () => {
  const tenant = "0A1B2C3D-0000-4000-8000-0123456789AB";
  const agent = "1A1B2C3D-0000-4000-8000-0123456789AC";
  const path = `/api/v1/admin/tenants/${tenant.toLowerCase()}/agents/${agent.toLowerCase()}/versions`;

  it("builds the request; the limit is optional, set or cleared", () => {
    expect(newVersion(tenant, agent, " Be precise. ", "boss", "", false)).toEqual({
      path,
      body: { instructions: "Be precise.", tier: "boss" },
    });
    expect(newVersion(tenant, agent, "x", "nano", " 900 ", false)).toMatchObject({
      body: { token_limit: 900 },
    });
    expect(newVersion(tenant, agent, "x", "nano", "", true)).toMatchObject({
      body: { clear_token_limit: true },
    });
  });

  it("says why it cannot be sent", () => {
    expect(newVersion("nope", agent, "x", "boss", "", false)).toMatch(/client id/);
    expect(newVersion(tenant, "nope", "x", "boss", "", false)).toMatch(/agent id/);
    expect(newVersion(tenant, agent, " ", "boss", "", false)).toMatch(/instructions/);
    expect(newVersion(tenant, agent, "x", "huge", "", false)).toMatch(/tier/);
    expect(newVersion(tenant, agent, "x", "boss", "0", false)).toMatch(/token limit/);
    expect(newVersion(tenant, agent, "x", "boss", "1.5", false)).toMatch(/token limit/);
    expect(newVersion(tenant, agent, "x", "boss", "5", true)).toMatch(/not both/);
  });
});

describe("skillChange", () => {
  const tenant = "0A1B2C3D-0000-4000-8000-0123456789AB";
  const agent = "1A1B2C3D-0000-4000-8000-0123456789AC";
  const skill = "2A1B2C3D-0000-4000-8000-0123456789AD";
  const base = `/api/v1/admin/tenants/${tenant.toLowerCase()}/agents/${agent.toLowerCase()}/skills`;

  it("builds an assignment with the pinned version and a removal without a body", () => {
    expect(skillChange(tenant, agent, ` ${skill} `, " 2 ", false)).toEqual({
      path: base,
      body: { skill_id: skill.toLowerCase(), version: 2 },
    });
    expect(skillChange(tenant, agent, skill, "", true)).toEqual({
      path: `${base}/${skill.toLowerCase()}`,
    });
  });

  it("says why it cannot be sent", () => {
    expect(skillChange("x", agent, skill, "1", false)).toMatch(/client id/);
    expect(skillChange(tenant, "x", skill, "1", false)).toMatch(/agent id/);
    expect(skillChange(tenant, agent, "x", "1", true)).toMatch(/skill id/);
    expect(skillChange(tenant, agent, skill, "", false)).toMatch(/version/);
    expect(skillChange(tenant, agent, skill, "0", false)).toMatch(/version/);
    expect(skillChange(tenant, agent, skill, "1.5", false)).toMatch(/version/);
  });
});

describe("newConnection and newMailbox", () => {
  const tenant = "0A1B2C3D-0000-4000-8000-0123456789AB";
  const connection = "3A1B2C3D-0000-4000-8000-0123456789AE";
  const agent = "1A1B2C3D-0000-4000-8000-0123456789AC";

  it("builds a connection request with the key only in the body", () => {
    const made = newConnection(` ${tenant} `, " agentmail ", " Desk ", " am_live_12345678 ");
    expect(made).toEqual({
      path: `/api/v1/admin/tenants/${tenant.toLowerCase()}/connections`,
      body: { connector_id: "agentmail", label: "Desk", api_key: "am_live_12345678" },
    });
    expect(JSON.stringify((made as { path: string }).path)).not.toContain("am_live");
  });

  it("says why a connection cannot be sent", () => {
    expect(newConnection("x", "agentmail", "Desk", "am_live_12345678")).toMatch(/client id/);
    expect(newConnection(tenant, "Bad Id", "Desk", "am_live_12345678")).toMatch(/connector/);
    expect(newConnection(tenant, "agentmail", " ", "am_live_12345678")).toMatch(/label/);
    expect(newConnection(tenant, "agentmail", "Desk", "short")).toMatch(/API key/);
  });

  it("builds a shared and a dedicated mailbox request", () => {
    const path = `/api/v1/admin/tenants/${tenant.toLowerCase()}/channels`;
    expect(newMailbox(tenant, connection, " desk ", " Desk ", "", false)).toEqual({
      path,
      body: {
        connection_id: connection.toLowerCase(),
        username: "desk",
        display_name: "Desk",
        can_send: false,
      },
    });
    expect(newMailbox(tenant, connection, "desk", "Desk", agent, true)).toMatchObject({
      body: { agent_id: agent.toLowerCase(), can_send: true },
    });
  });

  it("says why a mailbox cannot be sent", () => {
    expect(newMailbox("x", connection, "desk", "Desk", "", false)).toMatch(/client id/);
    expect(newMailbox(tenant, "x", "desk", "Desk", "", false)).toMatch(/connection id/);
    expect(newMailbox(tenant, connection, "Bad Name", "Desk", "", false)).toMatch(/mailbox name/);
    expect(newMailbox(tenant, connection, "desk", " ", "", false)).toMatch(/display name/);
    expect(newMailbox(tenant, connection, "desk", "Desk", "nope", false)).toMatch(/agent id/);
    expect(newMailbox(tenant, connection, "desk", "Desk", "", true)).toMatch(/dedicated/);
  });
});

describe("accessChange", () => {
  const tenant = "0A1B2C3D-0000-4000-8000-0123456789AB";
  const target = "3A1B2C3D-0000-4000-8000-0123456789AE";
  const agent = "1A1B2C3D-0000-4000-8000-0123456789AC";
  const base = `/api/v1/admin/tenants/${tenant.toLowerCase()}`;

  it("builds a mailbox change with the send flag, a removal without a body", () => {
    expect(accessChange(tenant, "mailbox", target, agent, false, true)).toEqual({
      method: "PUT",
      path: `${base}/channels/${target.toLowerCase()}/agents/${agent.toLowerCase()}`,
      body: { can_send: true },
    });
    expect(accessChange(tenant, "mailbox", target, agent, true, true)).toEqual({
      method: "DELETE",
      path: `${base}/channels/${target.toLowerCase()}/agents/${agent.toLowerCase()}`,
    });
  });

  it("builds a connection grant and its removal, never with a send flag", () => {
    expect(accessChange(tenant, "connection", target, agent, false, true)).toEqual({
      method: "PUT",
      path: `${base}/connections/${target.toLowerCase()}/grants/${agent.toLowerCase()}`,
    });
    expect(accessChange(tenant, "connection", target, agent, true, false)).toMatchObject({
      method: "DELETE",
    });
  });

  it("says why a change cannot be sent", () => {
    expect(accessChange("x", "mailbox", target, agent, false, false)).toMatch(/client id/);
    expect(accessChange(tenant, "other", target, agent, false, false)).toMatch(/Choose/);
    expect(accessChange(tenant, "mailbox", "x", agent, false, false)).toMatch(/mailbox id/);
    expect(accessChange(tenant, "connection", "x", agent, false, false)).toMatch(/connection id/);
    expect(accessChange(tenant, "mailbox", target, "x", false, false)).toMatch(/agent id/);
  });
});

describe("newEntitlements", () => {
  const tenant = "0A1B2C3D-0000-4000-8000-0123456789AB";

  it("builds the whole set, an empty limit meaning none", () => {
    expect(newEntitlements(` ${tenant} `, false, " 3 ")).toEqual({
      path: `/api/v1/admin/tenants/${tenant.toLowerCase()}/entitlements`,
      body: { mailboxes_enabled: false, max_agents: 3 },
    });
    expect(newEntitlements(tenant, true, "")).toMatchObject({
      body: { mailboxes_enabled: true, max_agents: null },
    });
    expect(newEntitlements(tenant, true, "0")).toMatchObject({ body: { max_agents: 0 } });
  });

  it("says why it cannot be sent", () => {
    expect(newEntitlements("x", true, "")).toMatch(/client id/);
    for (const bad of ["-1", "1.5", "abc", "1000001"])
      expect(newEntitlements(tenant, true, bad)).toMatch(/agent limit/);
  });
});

describe("monitorPath", () => {
  const tenant = "0A1B2C3D-0000-4000-8000-0123456789AB";
  const task = "1a1b2c3d-0000-4000-8000-0123456789ab";

  it("builds the overview and task paths", () => {
    const base = `/api/v1/admin/tenants/${tenant.toLowerCase()}`;
    expect(monitorPath(tenant, "")).toBe(`${base}/monitoring?window=50`);
    expect(monitorPath(` ${tenant} `, "7")).toBe(`${base}/monitoring?window=7`);
    expect(monitorPath(tenant, "7", task)).toBe(`${base}/tasks/${task}`);
  });

  it("refuses bad ids and windows", () => {
    for (const bad of ["0", "101", "x", "1.5"]) expect(monitorPath(tenant, bad)).toBe("");
    expect(monitorPath("x", "5")).toBe("");
    expect(monitorPath(tenant, "5", "nope")).toBe("");
  });
});

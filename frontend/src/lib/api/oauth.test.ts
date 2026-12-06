import { describe, expect, it } from "vitest";

import { failureText, readCallback } from "./oauth";

describe("the OAuth return", () => {
  it("completes only with both a state and a code", () => {
    expect(readCallback("?state=s&code=c")).toEqual({ kind: "complete", state: "s", code: "c" });
    for (const search of ["", "?state=s", "?code=c"])
      expect(readCallback(search)).toEqual({ kind: "invalid" });
  });

  it("treats any provider error as a refusal and keeps none of its text", () => {
    expect(readCallback("?error=access_denied&state=s&code=c")).toEqual({ kind: "denied" });
  });

  it("explains an expired sign-in and a missing permission", () => {
    expect(failureText(409, "x")).toContain("expired or was already used");
    expect(failureText(422, "x")).toContain("permission");
    expect(failureText(502, "x")).toBe("x");
    expect(failureText(409, "x", "account_mismatch")).toContain("different account");
    expect(failureText(409, "x", "account_unavailable")).toContain("could not check");
    expect(failureText(409, "x", "account_unknown")).toContain("Disconnect it");
    expect(failureText(409, "x", "Conflict")).toContain("expired or was already used");
  });
});

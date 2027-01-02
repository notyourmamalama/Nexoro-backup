import { expect, it } from "vitest";

import { ApiError } from "./client";
import { historyText, personLabel, refusal, type HistoryRow } from "./members";

const row = (change: Partial<HistoryRow>): HistoryRow => ({
  user_id: "11111111-aaaa",
  email: "ann@a.example",
  action: "added",
  role: "member",
  by: "22222222-bbbb",
  by_email: "me@a.example",
  at: "2027-01-02T00:00:00Z",
  ...change,
});

it("says what a refusal means, and leaves other errors to the page", () => {
  expect(refusal(new ApiError(409, "x", "last_owner"))).toMatch(/at least one owner/);
  expect(refusal(new ApiError(422, "x", "Invalid request"))).toMatch(/complete email/);
  expect(refusal(new ApiError(404, "x", "Not found"))).toMatch(/no longer/);
  expect(refusal(new ApiError(502, "x", "anything"))).toMatch(/sign-in service/);
  expect(refusal(new ApiError(503, "x", "Service unavailable"))).toBeNull();
  expect(refusal(new Error("x"))).toBeNull();
});

it("tells the history in plain words, also without an email address", () => {
  expect(historyText(row({}))).toBe("me@a.example added ann@a.example as member");
  expect(historyText(row({ action: "role_changed", role: "owner" }))).toBe(
    "me@a.example made ann@a.example an owner",
  );
  expect(historyText(row({ action: "removed", role: null, email: null }))).toBe(
    "me@a.example removed Account 11111111",
  );
  expect(historyText(row({ action: "removed", role: null, by: "11111111-aaaa" }))).toBe(
    "me@a.example left the workspace",
  );
  expect(personLabel(null, "abcdef1234")).toBe("Account abcdef12");
});

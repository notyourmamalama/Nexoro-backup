import { afterEach, expect, it, vi } from "vitest";

import { apiFetch } from "./client";
import {
  confirmedOther,
  listFound,
  matchingLine,
  waitingCounts,
  type FoundFact,
} from "./knowledge";

vi.mock("./client", async (original) => ({
  ...(await original<typeof import("./client")>()),
  apiFetch: vi.fn(),
}));

afterEach(() => vi.mocked(apiFetch).mockReset());

const fact = (id: string, conflicts: FoundFact["conflicts"] = []): FoundFact => ({
  id,
  source_id: id[0],
  content: id,
  evidence: { quote: id },
  conflicts,
});
const known = (kind: "duplicate" | "differs", verified: boolean) => [
  { kind, verified, memory_id: "m", existing: "Haircut: 40 EUR" },
];

it("asks nobody to confirm a fact again that is already confirmed", async () => {
  vi.mocked(apiFetch).mockResolvedValue([
    fact("a1"),
    fact("a2", known("duplicate", true)),
    fact("b1", known("duplicate", false)), // known, but nobody confirmed it yet
  ]);
  const waiting = await listFound("t");
  expect(waiting.map((f) => f.id)).toEqual(["a1", "b1"]);
  expect([...waitingCounts(waiting)]).toEqual([
    ["a", 1],
    ["b", 1],
  ]);
});

it("makes a person choose only when a CONFIRMED fact says something else", () => {
  expect(confirmedOther(fact("a", known("differs", true)))?.existing).toBe("Haircut: 40 EUR");
  expect(confirmedOther(fact("a", known("differs", false)))).toBeNull();
  expect(confirmedOther(fact("a"))).toBeNull();
});

it("shows the line that has the words, not the beginning of the document", () => {
  const text = "Price list\n\nHaircut: 40 EUR\nHaircut for children: 20 EUR";
  expect(matchingLine(text, "children haircut")).toBe("Haircut for children: 20 EUR");
  expect(matchingLine(text, "zzz")).toBe("Price list");
  expect(matchingLine("", "x")).toBe("");
  expect(matchingLine("x".repeat(300), "x")).toHaveLength(201);
});

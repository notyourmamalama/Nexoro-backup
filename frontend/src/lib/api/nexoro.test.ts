import { afterEach, expect, it, vi } from "vitest";

import { apiFetch, ApiError } from "./client";
import { listFiles, uploadsAllowed } from "./nexoro";

vi.mock("./client", async (original) => ({
  ...(await original<typeof import("./client")>()),
  apiFetch: vi.fn(),
}));

afterEach(() => vi.mocked(apiFetch).mockReset());

it("shows no files when the server has no file storage, so the task page still opens", async () => {
  vi.mocked(apiFetch).mockRejectedValue(new ApiError(503, "unavailable"));
  await expect(listFiles("t", "c")).resolves.toEqual([]);
});

it("still reports any other failure to load files", async () => {
  vi.mocked(apiFetch).mockRejectedValue(new ApiError(403, "refused"));
  await expect(listFiles("t", "c")).rejects.toThrow("refused");
});

it("offers files only when the server says so", async () => {
  vi.mocked(apiFetch).mockResolvedValueOnce({ allowed: true });
  await expect(uploadsAllowed("t")).resolves.toBe(true);
  vi.mocked(apiFetch).mockResolvedValueOnce({ allowed: false });
  await expect(uploadsAllowed("t")).resolves.toBe(false);
  vi.mocked(apiFetch).mockRejectedValueOnce(new ApiError(404, "an older server"));
  await expect(uploadsAllowed("t")).resolves.toBe(false);
});

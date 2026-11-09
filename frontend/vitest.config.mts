import { defineConfig } from "vitest/config";

// Phase 0: pure-logic unit tests only (no DOM), keeping dev dependencies minimal.
export default defineConfig({
  test: {
    environment: "node",
    include: ["src/**/*.test.ts"],
  },
});

import { defineConfig } from "vitest/config";

// Only the pure parts (the traffic curve, settings, choices) are tested here: the
// journeys themselves need k6 and a running shop (`task shop:traffic-smoke`).
export default defineConfig({
  test: {
    include: ["test/**/*.test.ts"],
    environment: "node",
    // Measured by `task test:cover -- loadtest`, against the floor in scripts/cover.py
    // (ADR 0080): what Node can run, so not the scripts that k6 does.
    coverage: {
      provider: "v8",
      include: ["src/**/*.ts"],
      exclude: ["api", "ingest", "journeys", "smoke", "traffic"].map((name) => `src/${name}.ts`),
      reporter: ["text", "html", "json-summary"],
      reportsDirectory: "coverage",
    },
  },
});

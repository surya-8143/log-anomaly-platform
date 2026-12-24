import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    include: ["test/**/*.test.ts"],
    environment: "node",
    // Measured by `task test:cover -- shop-storefront`, against the floor in
    // scripts/cover.py (ADR 0080); plain test runs skip it.
    coverage: {
      provider: "v8",
      include: ["src/**/*.ts"],
      // test/server.test.ts runs the entry point as its own process, which coverage
      // (measured inside the test worker) cannot see: it would always show 0 %.
      exclude: ["src/server.ts"],
      reporter: ["text", "html", "json-summary"],
      reportsDirectory: "coverage",
    },
  },
});

import { defineConfig } from "vitest/config";

// Only the pure parts (the traffic curve, settings, choices) are tested here: the
// journeys themselves need k6 and a running shop (`task shop:traffic-smoke`).
export default defineConfig({
  test: {
    include: ["test/**/*.test.ts"],
    environment: "node",
  },
});

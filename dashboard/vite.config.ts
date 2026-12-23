// Vite builds the dashboard (`npm run build` -> dist/) and serves it while it is written
// (`task dashboard:dev`, http://localhost:5173). The dev server forwards /api, the
// WebSocket too, to platform-api, so the page and the API share one website: the refresh
// cookie comes back and no CORS is needed (ADR 0062). nginx does the same in production.
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

const API = process.env["DASHBOARD_API"] ?? "http://127.0.0.1:8150";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
  server: {
    host: "localhost",
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": { target: API, ws: true },
    },
  },
  preview: {
    host: "localhost",
    port: 4173,
    strictPort: true,
    proxy: {
      "/api": { target: API, ws: true },
    },
  },
  test: {
    // The tests' clock is away from UTC, by a half hour too, so a test of local midnight
    // means the same here and in CI, whose machines run in UTC (ADR 0064).
    env: { TZ: "Asia/Kolkata" },
    // And their date locale is CI's, en-US, wherever they run (src/test/locale.ts).
    setupFiles: ["src/test/locale.ts"],
    projects: [
      // What is worked out (*.test.ts), in Node.
      { extends: true, test: { name: "unit", include: ["src/**/*.test.ts"] } },
      // What is drawn (*.test.tsx): React Testing Library in jsdom, the API faked by MSW
      // (ADR 0071).
      {
        extends: true,
        test: {
          name: "components",
          include: ["src/**/*.test.tsx"],
          environment: "jsdom",
          setupFiles: ["src/test/setup.ts"],
          // A file's first page waits for Vite to compile its code (lazy routes): seconds
          // when every file compiles at once.
          testTimeout: 20_000,
        },
      },
    ],
  },
});

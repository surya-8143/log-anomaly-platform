// ESLint "flat config": one file for every JS/TS workspace in the repo.
// Workspaces can add their own rules later (for example React rules in dashboard/).
import js from "@eslint/js";
import { defineConfig, globalIgnores } from "eslint/config";
import globals from "globals";
import tseslint from "typescript-eslint";

export default defineConfig([
  globalIgnores([
    "**/dist/",
    "**/build/",
    "**/coverage/",
    "**/.venv/",
    ".cache/", // local uv cache (see .env): JS files inside cached Python packages
    "playwright-report/",
    "test-results/",
    "ml/",
  ]),
  {
    files: ["**/*.{js,mjs,cjs,ts,mts,cts,tsx}"],
    extends: [js.configs.recommended, tseslint.configs.recommended],
    languageOptions: {
      globals: globals.node,
    },
  },
]);

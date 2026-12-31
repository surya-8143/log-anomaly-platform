// Builds the page that plays a recording (ADR 0111) into replay/dist/, for GitHub Pages:
// `npm run replay:build`, and `npm run replay:preview` to look at it. The dashboard itself is
// built by vite.config.ts and has nothing of this.
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";
import { defineConfig, type Plugin } from "vite";

/** Where GitHub Pages serves this repository's site. */
const BASE = "/log-anomaly-platform/";

/**
 * What nginx does for the dashboard (nginx.conf), as far as a folder of files can: the same
 * Content-Security-Policy, in the page itself, and every address opens the page, since GitHub
 * Pages shows 404.html for an address that is no file.
 */
const POLICY = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self'",
  "img-src 'self'",
  "font-src 'self'",
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'self'",
].join("; ");

function forPages(): Plugin {
  return {
    name: "for-github-pages",
    apply: "build",
    enforce: "post",
    transformIndexHtml: () => [
      {
        tag: "meta",
        attrs: { "http-equiv": "Content-Security-Policy", content: POLICY },
        injectTo: "head-prepend",
      },
    ],
    generateBundle(_options, bundle) {
      const page = bundle["replay.html"];
      if (page?.type !== "asset") throw new Error("the build made no replay.html");
      delete bundle["replay.html"];
      for (const fileName of ["index.html", "404.html"])
        this.emitFile({ type: "asset", fileName, source: page.source });
    },
  };
}

export default defineConfig({
  root: fileURLToPath(new URL(".", import.meta.url)),
  base: BASE,
  plugins: [react(), tailwindcss(), forPages()],
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
  build: {
    outDir: "replay/dist",
    rollupOptions: { input: "replay.html" },
  },
  preview: { host: "localhost", port: 4174, strictPort: true },
});

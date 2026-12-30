// The website that plays the recording (ADR 0111), built as pages.yml builds it: into files
// that GitHub Pages serves from a folder of its domain, without any setting of ours.
import { fileURLToPath } from "node:url";
import { build, type Rollup } from "vite";
import { beforeAll, describe, expect, it } from "vitest";

const BASE = "/log-anomaly-platform/";
let files: Map<string, string>;

beforeAll(async () => {
  const configFile = fileURLToPath(new URL("../vite.replay.config.ts", import.meta.url));
  const built = (await build({
    configFile,
    logLevel: "error",
    build: { write: false },
  })) as Rollup.RollupOutput;
  files = new Map(
    built.output.map((file) => [
      file.fileName,
      file.type === "chunk" ? file.code : String(file.source),
    ]),
  );
}, 120_000);

describe("the website", () => {
  it("opens at its address, and at every page's own", () => {
    expect(files.get("index.html")).toContain('<div id="bar">');
    expect(files.get("404.html")).toBe(files.get("index.html"));
    expect([...files.keys()].filter((name) => name.endsWith(".html"))).toHaveLength(2);
  });

  it("finds its files in its folder", () => {
    const page = files.get("index.html") ?? "";
    const links = [...page.matchAll(/(?:src|href)="([^"]+)"/g)].map(([, link]) => String(link));
    expect(links.length).toBeGreaterThan(3);
    for (const link of links) {
      expect(link.startsWith(BASE)).toBe(true);
      const name = link.slice(BASE.length);
      if (name !== "theme.js") expect([...files.keys()]).toContain(name); // public/ is copied
    }
  });

  it("allows only its own files, before anything is loaded", () => {
    const page = files.get("index.html") ?? "";
    const policy = page.indexOf("Content-Security-Policy");
    expect(policy).toBeGreaterThan(0);
    expect(policy).toBeLessThan(page.indexOf("<script"));
    expect(page).toContain("connect-src &#39;self&#39;");
    expect(page).not.toMatch(/unsafe|https?:/);
    expect(page).not.toMatch(/<script(?![^>]*\ssrc=)[^>]*>/); // none written in the page
  });

  it("brings the recording as a file with a name of its own", () => {
    const recordings = [...files.keys()].filter((name) => name.includes("recording"));
    expect(recordings).toEqual([expect.stringMatching(/^assets\/recording-[\w-]+\.json$/)]);
  });
});

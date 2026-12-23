// The component tests' setup (vite.config.ts, the "components" project, jsdom; ADR 0071).
import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterAll, afterEach, beforeAll, expect } from "vitest";
import { setTheme } from "@/theme";
import { server } from "./server";

// jsdom draws nothing, so it has no ResizeObserver: an element never changes size there.
class StillObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}
globalThis.ResizeObserver ??= StillObserver;

// Nor scrolling: React Router's ScrollRestoration scrolls on each page, and an opened log
// line scrolls itself into view.
window.scrollTo = () => {};
Element.prototype.scrollIntoView ??= () => {};

// Nor media queries: the system's theme is light here.
window.matchMedia ??= (media: string) =>
  ({
    media,
    matches: false,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }) satisfies MediaQueryList;

// A request or socket no handler answers fails its test: otherwise a page could quietly say
// "The API cannot be reached" for a request the test never planned, and still pass.
const unanswered: string[] = [];
function nameOf(frame: { protocol: string; data: unknown }): string {
  const data = frame.data as { request?: Request };
  return data.request === undefined
    ? frame.protocol
    : `${data.request.method} ${new URL(data.request.url).pathname}`;
}
beforeAll(() =>
  server.listen({
    onUnhandledFrame: ({ frame, defaults }) => {
      unanswered.push(nameOf(frame));
      defaults.error();
    },
  }),
);
afterEach(() => {
  cleanup();
  server.resetHandlers();
  setTheme("system"); // the theme module keeps the choice, as the page does
  localStorage.clear();
  document.documentElement.className = "";
  document.title = "";
  expect(unanswered.splice(0), "requests no handler answered").toEqual([]);
});
afterAll(() => server.close());

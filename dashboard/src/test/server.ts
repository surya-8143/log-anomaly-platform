import { setupServer } from "msw/node";

/**
 * The API, faked by MSW for the component tests (ADR 0071): each test gives the routes it
 * reads with `server.use(...)`; a request no handler takes fails the test (setup.ts).
 */
export const server = setupServer();

/** A path of the API, as the page asks for it: on the page's own origin (ADR 0062). */
export function at(path: `/api/${string}`): string {
  return new URL(path, location.origin).href;
}

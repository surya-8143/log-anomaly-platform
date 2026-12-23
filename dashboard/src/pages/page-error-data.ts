/** What a page that could not be shown says (ADR 0069), apart from React so it can be tested. */
import { isRouteErrorResponse } from "react-router";

/**
 * Whether the page's code could not be fetched: the dashboard was updated since the tab
 * opened (the old files are gone), or the connection dropped. Each browser words it its
 * own way: Chrome and Edge, Firefox, Safari.
 */
export function isStaleCode(error: unknown): boolean {
  if (!(error instanceof Error)) return false;
  return /dynamically imported module|error loading dynamically imported module|importing a module script failed/i.test(
    error.message,
  );
}

/** The error in a line, for the part of the page that says what went wrong. */
export function errorText(error: unknown): string {
  if (isRouteErrorResponse(error)) return `${error.status} ${error.statusText}`.trim();
  if (error instanceof Error) return error.message || error.name;
  return String(error);
}

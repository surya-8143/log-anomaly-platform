import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { userEvent } from "@testing-library/user-event";
import type { ReactNode } from "react";
import { createMemoryRouter } from "react-router";
import { RouterProvider } from "react-router/dom";
import { createApi } from "@/api/client";
import { ApiContext } from "@/api/context";
import { QUERY_DEFAULTS } from "@/api/queries";
import type { Me } from "@/api/session";
import { routes } from "@/routes";

export const VIEWER: Me = { username: "demo", role: "viewer" };

/**
 * What a component needs from the app: the API's client on the page's origin (MSW answers
 * it), a session, and a fresh query cache. The cache asks once, unless `retry` (the app's
 * own rule, ADR 0070) is asked for.
 */
export function appContext({
  user = VIEWER,
  retry = false,
}: { user?: Me | null; retry?: boolean } = {}) {
  const { api, session } = createApi(location.origin);
  if (user !== null)
    session.signedIn({ access_token: "a-token", token_type: "bearer", expires_in: 900, user });
  const queries = new QueryClient({
    defaultOptions: {
      ...QUERY_DEFAULTS,
      queries: { ...QUERY_DEFAULTS.queries, ...(retry ? {} : { retry: false }) },
    },
  });
  const wrap = (children: ReactNode) => (
    <ApiContext value={{ api, session }}>
      <QueryClientProvider client={queries}>{children}</QueryClientProvider>
    </ApiContext>
  );
  return { api, session, queries, wrap };
}

/** A component inside the app's context. */
export function renderWith(ui: ReactNode, options?: Parameters<typeof appContext>[0]) {
  const app = appContext(options);
  const user = userEvent.setup();
  return { ...app, user, ...render(app.wrap(ui)) };
}

/** The dashboard at `path`, signed in, with its real routes and frame. */
export async function renderAt(path: string, options?: Parameters<typeof appContext>[0]) {
  const app = appContext(options);
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  const user = userEvent.setup();
  const view = render(app.wrap(<RouterProvider router={router} />));
  // The page's code is fetched first (lazy routes): a file's first page waits for Vite to
  // compile it, seconds when every file compiles at once. Found at once, after that.
  await screen.findByRole("main", {}, { timeout: 15_000 });
  return { ...app, router, user, ...view };
}

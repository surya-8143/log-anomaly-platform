import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { LoaderCircle } from "lucide-react";
import { useEffect, useState, useSyncExternalStore } from "react";
import { RouterProvider } from "react-router/dom";
import { ApiError, createApi } from "@/api/client";
import { ApiContext } from "@/api/context";
import { SignIn } from "@/pages/sign-in";
import { router } from "@/router";

const { api, session } = createApi();

const queries = new QueryClient({
  defaultOptions: {
    queries: {
      // A refusal (4xx) will not change by asking again; a failure (5xx, no answer) may.
      retry: (failures, error) =>
        failures < 2 && !(error instanceof ApiError && error.status < 500),
      staleTime: 10_000,
    },
  },
});

// What one signed-in user read is never shown to the next.
session.subscribe(() => {
  if (session.user() === null) queries.clear();
});

/**
 * The page: first whether the refresh cookie still signs in (a reload forgets the access
 * token, ADR 0063), then the sign-in page or the dashboard. The address stays as it was,
 * so a link to a page opens that page once signed in.
 */
export function App() {
  const user = useSyncExternalStore(session.subscribe, session.user);
  const [resumed, setResumed] = useState(false);

  useEffect(() => {
    void session.refresh().finally(() => setResumed(true));
  }, []);

  return (
    <ApiContext value={{ api, session }}>
      <QueryClientProvider client={queries}>
        {!resumed ? (
          <div className="flex min-h-svh items-center justify-center" role="status">
            <LoaderCircle className="size-6 animate-spin text-muted-foreground" />
            <span className="sr-only">Signing in…</span>
          </div>
        ) : user === null ? (
          <SignIn />
        ) : (
          <RouterProvider router={router} />
        )}
      </QueryClientProvider>
    </ApiContext>
  );
}

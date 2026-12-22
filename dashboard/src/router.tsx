import { createBrowserRouter } from "react-router";
import { Layout } from "@/components/layout";
import { NotFound } from "@/pages/not-found";
import { Placeholder } from "@/pages/placeholder";

/**
 * The address bar's paths (navigation.ts), drawn inside the sidebar's layout. Each page's
 * code is fetched the first time it is opened (ADR 0065): the charts' d3 and the list's
 * virtualizer are not needed before.
 */
export const router = createBrowserRouter([
  {
    element: <Layout />,
    children: [
      {
        index: true,
        lazy: () => import("@/pages/overview").then((page) => ({ Component: page.Overview })),
      },
      {
        path: "logs",
        lazy: () => import("@/pages/live-logs").then((page) => ({ Component: page.LiveLogs })),
      },
      {
        path: "traces/:traceId",
        lazy: () => import("@/pages/trace").then((page) => ({ Component: page.Trace })),
      },
      { path: "incidents", element: <Placeholder title="Incidents" /> },
      { path: "incidents/:incidentId", element: <Placeholder title="Incident" /> },
      { path: "templates", element: <Placeholder title="Templates" /> },
      { path: "models", element: <Placeholder title="Models" /> },
      { path: "chaos", element: <Placeholder title="Chaos Lab" /> },
      { path: "*", element: <NotFound /> },
    ],
  },
]);

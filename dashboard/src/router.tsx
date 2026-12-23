import { createBrowserRouter } from "react-router";
import { Layout } from "@/components/layout";
import { Waiting } from "@/components/states";
import { NotFound } from "@/pages/not-found";
import { PageError } from "@/pages/page-error";

/**
 * The address bar's paths (navigation.ts), drawn inside the sidebar's layout. Each page's
 * code is fetched the first time it is opened (ADR 0065): the charts' d3 and the list's
 * virtualizer are not needed before. Until the first page's code has come, the page shows
 * that it is loading (React Router's HydrateFallback).
 *
 * Each route's `handle.title` names the tab (ADR 0069). A page whose code cannot be fetched,
 * or that fails while it is drawn, shows PageError inside the layout, so the sidebar stays;
 * the layout's own failure shows it alone.
 */
export const router = createBrowserRouter([
  {
    element: <Layout />,
    HydrateFallback: Loading,
    ErrorBoundary: PageError,
    children: [
      {
        ErrorBoundary: PageError,
        children: [
          {
            index: true,
            handle: { title: "Overview" },
            lazy: () => import("@/pages/overview").then((page) => ({ Component: page.Overview })),
          },
          {
            path: "logs",
            handle: { title: "Live Logs" },
            lazy: () => import("@/pages/live-logs").then((page) => ({ Component: page.LiveLogs })),
          },
          {
            path: "traces/:traceId",
            handle: { title: "Trace" },
            lazy: () => import("@/pages/trace").then((page) => ({ Component: page.Trace })),
          },
          {
            path: "incidents",
            handle: { title: "Incidents" },
            lazy: () => import("@/pages/incidents").then((page) => ({ Component: page.Incidents })),
          },
          {
            path: "incidents/:incidentId",
            handle: { title: "Incident" },
            lazy: () =>
              import("@/pages/incident").then((page) => ({ Component: page.IncidentPage })),
          },
          {
            path: "templates",
            handle: { title: "Templates" },
            lazy: () => import("@/pages/templates").then((page) => ({ Component: page.Templates })),
          },
          {
            path: "models",
            handle: { title: "Models" },
            lazy: () => import("@/pages/models").then((page) => ({ Component: page.Models })),
          },
          {
            path: "chaos",
            handle: { title: "Chaos Lab" },
            lazy: () => import("@/pages/chaos-lab").then((page) => ({ Component: page.ChaosLab })),
          },
          { path: "*", handle: { title: "No such page" }, element: <NotFound /> },
        ],
      },
    ],
  },
]);

function Loading() {
  return (
    <div className="p-6">
      <Waiting>Loading the page…</Waiting>
    </div>
  );
}

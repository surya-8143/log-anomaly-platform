import { createBrowserRouter } from "react-router";
import { Layout } from "@/components/layout";
import { Waiting } from "@/components/states";
import { NotFound } from "@/pages/not-found";

/**
 * The address bar's paths (navigation.ts), drawn inside the sidebar's layout. Each page's
 * code is fetched the first time it is opened (ADR 0065): the charts' d3 and the list's
 * virtualizer are not needed before. Until the first page's code has come, the page shows
 * that it is loading (React Router's HydrateFallback).
 */
export const router = createBrowserRouter([
  {
    element: <Layout />,
    HydrateFallback: Loading,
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
      {
        path: "incidents",
        lazy: () => import("@/pages/incidents").then((page) => ({ Component: page.Incidents })),
      },
      {
        path: "incidents/:incidentId",
        lazy: () => import("@/pages/incident").then((page) => ({ Component: page.IncidentPage })),
      },
      {
        path: "templates",
        lazy: () => import("@/pages/templates").then((page) => ({ Component: page.Templates })),
      },
      {
        path: "models",
        lazy: () => import("@/pages/models").then((page) => ({ Component: page.Models })),
      },
      {
        path: "chaos",
        lazy: () => import("@/pages/chaos-lab").then((page) => ({ Component: page.ChaosLab })),
      },
      { path: "*", element: <NotFound /> },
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

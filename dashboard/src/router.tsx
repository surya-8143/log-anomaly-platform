import { createBrowserRouter } from "react-router";
import { Layout } from "@/components/layout";
import { NotFound } from "@/pages/not-found";
import { Overview } from "@/pages/overview";
import { Placeholder } from "@/pages/placeholder";

/** The address bar's paths (navigation.ts), drawn inside the sidebar's layout. */
export const router = createBrowserRouter([
  {
    element: <Layout />,
    children: [
      { index: true, element: <Overview /> },
      { path: "logs", element: <Placeholder title="Live Logs" /> },
      { path: "incidents", element: <Placeholder title="Incidents" /> },
      { path: "incidents/:incidentId", element: <Placeholder title="Incident" /> },
      { path: "templates", element: <Placeholder title="Templates" /> },
      { path: "models", element: <Placeholder title="Models" /> },
      { path: "chaos", element: <Placeholder title="Chaos Lab" /> },
      { path: "*", element: <NotFound /> },
    ],
  },
]);

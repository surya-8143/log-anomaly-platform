import { createBrowserRouter } from "react-router";
import { routes } from "./routes";

/**
 * The address bar's router over the dashboard's routes (routes.tsx); tests use a memory one.
 * The dashboard is at its website's root; its recording (ADR 0111) is in a folder.
 */
export const router = createBrowserRouter(routes, { basename: import.meta.env.BASE_URL });

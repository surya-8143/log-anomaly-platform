import { createBrowserRouter } from "react-router";
import { routes } from "./routes";

/** The address bar's router over the dashboard's routes (routes.tsx); tests use a memory one. */
export const router = createBrowserRouter(routes);

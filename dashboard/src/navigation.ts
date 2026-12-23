/**
 * The dashboard's pages (PLAN task 7.2), in the order the sidebar lists them. Their paths
 * are the page's own: everything under /api is the API's (ADR 0062).
 */
import {
  Brain,
  FlaskConical,
  LayoutDashboard,
  ScrollText,
  Shapes,
  Siren,
  type LucideIcon,
} from "lucide-react";

export interface Page {
  path: string;
  title: string;
  icon: LucideIcon;
}

export const PAGES: readonly Page[] = [
  { path: "/", title: "Overview", icon: LayoutDashboard },
  { path: "/logs", title: "Live Logs", icon: ScrollText },
  { path: "/incidents", title: "Incidents", icon: Siren },
  { path: "/templates", title: "Templates", icon: Shapes },
  { path: "/models", title: "Models", icon: Brain },
  { path: "/chaos", title: "Chaos Lab", icon: FlaskConical },
];

export const APP = "Log anomaly platform";

/**
 * The tab's title: the page's (the last of the open routes' `handle.title`), then the app's,
 * so that tabs and the history tell pages apart.
 */
export function documentTitle(titles: readonly (string | undefined)[]): string {
  const page = titles.findLast((title) => title !== undefined);
  return page === undefined ? APP : `${page} · ${APP}`;
}

/** The title an open route gives in its `handle`, if any. */
export function titleIn(handle: unknown): string | undefined {
  if (typeof handle !== "object" || handle === null || !("title" in handle)) return undefined;
  return typeof handle.title === "string" ? handle.title : undefined;
}

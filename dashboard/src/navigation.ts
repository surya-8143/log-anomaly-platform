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

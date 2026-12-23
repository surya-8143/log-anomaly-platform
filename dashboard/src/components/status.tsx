import {
  CircleAlert,
  CircleCheck,
  OctagonAlert,
  TriangleAlert,
  type LucideIcon,
} from "lucide-react";
import { cn } from "@/lib/utils";

export type Level = "good" | "warning" | "serious" | "critical";

const ICONS: Record<Level, LucideIcon> = {
  good: CircleCheck,
  warning: CircleAlert,
  serious: TriangleAlert,
  critical: OctagonAlert,
};

/** An incident's severity as a status level. */
export const SEVERITY: Record<string, Level> = {
  minor: "warning",
  major: "serious",
  critical: "critical",
};

/**
 * A state, as an icon in its status colour and a word in the text's: never the colour
 * alone (ADR 0064). Status colours are kept for states, never for a series.
 */
export function Status({
  level,
  label,
  className,
}: {
  level: Level;
  label: string;
  className?: string;
}) {
  const Icon = ICONS[level];
  return (
    <span className={cn("inline-flex items-center gap-1.5", className)}>
      <Icon className="size-4 shrink-0" style={{ color: `var(--status-${level})` }} aria-hidden />
      {label}
    </span>
  );
}

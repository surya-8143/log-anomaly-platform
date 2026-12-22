import { Status, type Level } from "./status";

/** A log level's state: warn and worse are states to notice; the others are plain words. */
const AS_STATUS: Record<string, Level> = { warn: "warning", error: "serious", fatal: "critical" };

/** A log line's level, with an icon from warn up; "none" for a line that was not JSON. */
export function LogLevel({ severity }: { severity: string | null }) {
  const level = severity === null ? undefined : AS_STATUS[severity];
  if (level !== undefined && severity !== null) return <Status level={level} label={severity} />;
  return <span className="text-muted-foreground">{severity ?? "none"}</span>;
}

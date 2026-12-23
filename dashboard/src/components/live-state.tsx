import { LoaderCircle, Pause } from "lucide-react";
import type { LiveStatus } from "@/live/socket";
import { Status } from "./status";

/** The live feed's state, as a page's header shows it; `paused` when the page holds it. */
export function LiveState({ status, paused = false }: { status: LiveStatus; paused?: boolean }) {
  if (status === "live" && paused) {
    return (
      <span className="inline-flex items-center gap-1.5 text-sm">
        <Pause className="size-4" aria-hidden /> Paused
      </span>
    );
  }
  switch (status) {
    case "live":
      return <Status level="good" label="Live" className="text-sm" />;
    case "connecting":
      return (
        <span className="inline-flex items-center gap-1.5 text-sm text-muted-foreground">
          <LoaderCircle className="size-4 animate-spin" aria-hidden /> Connecting…
        </span>
      );
    case "reconnecting":
      return <Status level="warning" label="Reconnecting…" className="text-sm" />;
    case "signed-out":
      return <Status level="serious" label="Signed out" className="text-sm" />;
  }
}

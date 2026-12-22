import { useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/**
 * A chart in its card: its title and what it shows, and a switch to its table, the twin
 * every chart has. While new data loads, the old drawing stays, dimmed, so nothing jumps.
 */
export function ChartFigure({
  title,
  description,
  chart,
  table,
  busy = false,
}: {
  title: string;
  description?: string;
  chart: ReactNode;
  table: ReactNode;
  busy?: boolean;
}) {
  const [asTable, setAsTable] = useState(false);
  return (
    <figure className="flex flex-col gap-3 rounded-xl border bg-card p-4 text-card-foreground">
      <div className="flex items-start justify-between gap-4">
        <figcaption>
          <p className="font-medium">{title}</p>
          {description !== undefined && (
            <p className="text-sm text-muted-foreground">{description}</p>
          )}
        </figcaption>
        <Button
          variant="ghost"
          size="sm"
          aria-pressed={asTable}
          onClick={() => setAsTable((shown) => !shown)}
        >
          {asTable ? "Chart" : "Table"}
        </Button>
      </div>
      <div className={cn("transition-opacity", busy && "opacity-60")} aria-busy={busy}>
        {asTable ? table : chart}
      </div>
    </figure>
  );
}

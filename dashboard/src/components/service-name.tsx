import { colorOf } from "@/charts/colors";
import { shortName } from "@/pages/overview-data";

/** A service's name by its colour's key (ADR 0064): the colour helps, the name says. */
export function ServiceName({ service }: { service: string }) {
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <span
        className="size-2 shrink-0 rounded-full"
        style={{ background: colorOf(service, [service]) }}
        aria-hidden
      />
      <span className="truncate">{shortName(service)}</span>
    </span>
  );
}

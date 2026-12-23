import { LoaderCircle, RotateCw, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import { ApiError, worthAgain } from "@/api/client";
import { clock } from "@/charts/format";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { stateOf, type Asked } from "./states-data";

/**
 * A part of the page that shows what a query answered, by `stateOf`: `waiting` until a first
 * answer; `Refused` for a failure with nothing to show; the data, and above it a note when it
 * is an earlier answer that asking again did not replace. `words` puts a page's own words in
 * place of the API's for an error it knows.
 */
export function Answer<T>({
  query,
  waiting,
  words,
  children,
}: {
  query: Asked<T>;
  waiting: string;
  words?: (error: Error) => ReactNode;
  children: (data: T) => ReactNode;
}) {
  const state = stateOf(query);
  // Refused first: a failed query whose data was borrowed has none of its own.
  if (state === "refused" && query.error !== null)
    return <Refused error={query.error} words={words?.(query.error)} again={query} />;
  if (state === "waiting" || query.data === undefined) return <Waiting>{waiting}</Waiting>;
  return (
    <>
      {state === "stale" && query.error !== null && <Stale query={query} error={query.error} />}
      {children(query.data)}
    </>
  );
}

/** A part of the page waiting for the API. */
export function Waiting({ children }: { children: ReactNode }) {
  return (
    <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
      <LoaderCircle className="size-4 animate-spin" aria-hidden />
      {children}
    </p>
  );
}

/** The error's words: the API's (the problem's detail), or that it cannot be reached. */
export function said(error: Error): string {
  return error instanceof ApiError ? error.message : "The API cannot be reached.";
}

/**
 * What the API refused, or that it cannot be reached (`words` in their place), and with
 * `again` a "Try again" button unless the request itself was refused, which would be again.
 */
export function Refused({
  error,
  words,
  again,
}: {
  error: Error;
  words?: ReactNode;
  again?: Asked<unknown> | undefined;
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
      <p role="alert" className="text-sm text-destructive">
        {words ?? said(error)}
      </p>
      {again !== undefined && worthAgain(error) && <TryAgain query={again} />}
    </div>
  );
}

/** The data shown is from an earlier answer: asking again failed. */
function Stale({ query, error }: { query: Asked<unknown>; error: Error }) {
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-dashed px-3 py-2 text-sm"
    >
      <TriangleAlert
        className="size-4 shrink-0"
        style={{ color: "var(--status-warning)" }}
        aria-hidden
      />
      <p className="min-w-0 flex-1">
        Shown as the API answered at {clock(new Date(query.dataUpdatedAt))}: asking again failed.{" "}
        <span className="text-muted-foreground">{said(error)}</span>
      </p>
      {worthAgain(error) && <TryAgain query={query} />}
    </div>
  );
}

/** Never disabled while it asks: a disabled button would drop the keyboard's focus. */
function TryAgain({ query }: { query: Asked<unknown> }) {
  return (
    <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
      <RotateCw className={cn("size-4", query.isFetching && "animate-spin")} aria-hidden />
      {query.isFetching ? "Asking again…" : "Try again"}
    </Button>
  );
}

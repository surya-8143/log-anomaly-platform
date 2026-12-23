import { Link, useRouteError } from "react-router";
import { Button } from "@/components/ui/button";
import { errorText, isStaleCode } from "./page-error-data";

/**
 * A page that could not be shown (ADR 0069): its code could not be fetched, or it failed
 * while drawing. The sidebar stays, and so do the other pages; reloading fetches the
 * dashboard's newest code.
 */
export function PageError() {
  const error = useRouteError();
  const stale = isStaleCode(error);
  return (
    <section role="alert" className="flex max-w-prose flex-col gap-3">
      <h1 className="text-xl font-semibold">This page could not be shown</h1>
      <p className="text-sm text-muted-foreground">
        {stale
          ? "Its code could not be fetched: the dashboard may have been updated since this tab was opened, or the connection dropped. Reloading fetches it again."
          : "It failed while it was being drawn. The other pages still work; reloading may help."}
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <Button size="sm" onClick={() => window.location.reload()}>
          Reload the page
        </Button>
        <Link to="/" className="text-sm underline underline-offset-4">
          Back to the overview
        </Link>
      </div>
      <details className="text-sm">
        <summary className="cursor-pointer text-muted-foreground">What went wrong</summary>
        <p className="mt-2 font-mono text-xs wrap-break-word">{errorText(error)}</p>
      </details>
    </section>
  );
}

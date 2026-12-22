import { LoaderCircle } from "lucide-react";
import type { ReactNode } from "react";
import { ApiError } from "@/api/client";

/** A part of the page waiting for the API. */
export function Waiting({ children }: { children: ReactNode }) {
  return (
    <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
      <LoaderCircle className="size-4 animate-spin" aria-hidden />
      {children}
    </p>
  );
}

/** What the API refused, in its words (the problem's detail), or that it cannot be reached. */
export function Refused({ error }: { error: Error }) {
  return (
    <p role="alert" className="text-sm text-destructive">
      {error instanceof ApiError ? error.message : "The API cannot be reached."}
    </p>
  );
}

import type { DefaultOptions } from "@tanstack/react-query";
import { retryAtOnce } from "./client";

/** The queries' defaults: asked again at most twice, by `retryAtOnce` (ADR 0070). */
export const QUERY_DEFAULTS = {
  queries: {
    retry: (failures: number, error: Error) => failures < 2 && retryAtOnce(error),
    staleTime: 10_000,
  },
} satisfies DefaultOptions;

/** What a part of a page needs of its query (useQuery's or useInfiniteQuery's result). */
export interface Asked<T> {
  data: T | undefined;
  error: Error | null;
  dataUpdatedAt: number;
  isFetching: boolean;
  isPlaceholderData: boolean;
  refetch: () => unknown;
}

/**
 * What a part shows of its query (ADR 0070): waiting (no answer yet), refused (a failure and
 * nothing to show), answered, or stale (an earlier answer, kept when asking again failed: a
 * poll, the tab shown again). Data borrowed from another key (`placeholderData`, such as
 * the previous span's) is nothing to show once its own request failed: it answers another
 * question.
 */
export function stateOf(query: Asked<unknown>): "waiting" | "refused" | "answered" | "stale" {
  if (query.error === null) return query.data === undefined ? "waiting" : "answered";
  return query.data === undefined || query.isPlaceholderData ? "refused" : "stale";
}

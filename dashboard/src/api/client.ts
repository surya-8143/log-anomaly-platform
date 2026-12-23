/**
 * The typed client (ADR 0063): openapi-fetch, checked against the types openapi-typescript
 * writes from contracts/openapi.json (`npm run api:types`), so a path, a parameter or a
 * field the API does not have fails `npm run typecheck`, not the page.
 */
import createClient, { type Client } from "openapi-fetch";
import type { components, paths } from "./schema";
import { Session } from "./session";

export type Api = Client<paths>;
export type Problem = components["schemas"]["Problem"];

/** An answer the API refused, with its problem details (RFC 9457, ADR 0057) if it sent them. */
export class ApiError extends Error {
  readonly status: number;
  readonly problem: Problem | undefined;

  constructor(status: number, problem: Problem | undefined) {
    super(problem?.detail ?? `the API answered ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.problem = problem;
  }
}

/**
 * Whether asking again in a second may answer otherwise: no answer, or a failure (5xx). Not a
 * refusal (4xx), and not a 503, the API saying that a service it asks (MLflow,
 * chaos-controller) is down, which takes longer than a retry to change (ADR 0070).
 */
export function retryAtOnce(error: Error): boolean {
  return !(error instanceof ApiError && (error.status < 500 || error.status === 503));
}

/**
 * Whether the reader's "Try again" may help: anything but a refusal of the request itself.
 * A 429 may (the limit counts a minute), and a 503 may, once the service it names is up.
 */
export function worthAgain(error: Error): boolean {
  return !(error instanceof ApiError && error.status < 500 && error.status !== 429);
}

/** The data of an answer, or an ApiError: what TanStack Query's functions return or throw. */
export async function answer<T>(
  pending: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await pending;
  if (!response.ok) throw new ApiError(response.status, isProblem(error) ? error : undefined);
  return data as T;
}

function isProblem(error: unknown): error is Problem {
  return typeof error === "object" && error !== null && "status" in error && "title" in error;
}

/**
 * The API's client and the session it signs requests with. The paths start with /api, so on
 * the page `baseUrl` is the page's own origin, "" (ADR 0062); tests give their own `fetch`.
 */
export function createApi(
  baseUrl = "",
  fetch: typeof globalThis.fetch = globalThis.fetch,
): { api: Api; session: Session } {
  // The refresh has a client of its own: the session's middleware must not see its 401.
  const plain = createClient<paths>({ baseUrl, fetch });
  const session = new Session(async () => {
    const { data, response } = await plain.POST("/api/auth/refresh");
    if (data !== undefined) return data;
    if (response.status === 401) return null; // no cookie, or one the API no longer takes
    throw new ApiError(response.status, undefined); // rate-limited or down: try again later
  });
  const api = createClient<paths>({ baseUrl, fetch });
  api.use(session.middleware);
  return { api, session };
}

/**
 * Who is signed in, and the access token the API's routes need (ADR 0049, 0063).
 *
 * The access token lives in this page's memory only, never in storage a script could read
 * later. The refresh token is an httpOnly cookie the page never sees: the browser sends it to
 * /api/auth/refresh, which answers with a new access token and replaces the cookie. When a
 * route answers 401, the access token has expired: the middleware refreshes once and sends
 * the request again. Requests refused at the same time share that one refresh, since each
 * refresh replaces the cookie the others would send.
 */
import type { Middleware } from "openapi-fetch";
import type { components, paths } from "./schema";

export type SignedIn = components["schemas"]["SignedIn"];
export type Me = components["schemas"]["Me"];

/** Asks the API for a new access token with the refresh cookie: null if it is refused. */
export type Refresh = () => Promise<SignedIn | null>;

/** Routes whose 401 means what it says (a wrong password, no cookie): never refreshed for. */
const AS_ANSWERED = new Set<string>([
  "/api/auth/login",
  "/api/auth/demo",
  "/api/auth/refresh",
  "/api/auth/logout",
] satisfies (keyof paths)[]);

interface Sent {
  request: Request; // a copy, made before it was sent, so it can be sent again
  token: string | null; // the access token it carried
}

export class Session {
  readonly #refresh: Refresh;
  #token: string | null = null;
  #user: Me | null = null;
  #refreshing: Promise<boolean> | null = null;
  readonly #listeners = new Set<() => void>();
  readonly #sent = new Map<string, Sent>();

  constructor(refresh: Refresh) {
    this.#refresh = refresh;
  }

  /** Who is signed in, or null. */
  readonly user = (): Me | null => this.#user;

  /** Calls `listener` whenever who is signed in changes; returns how to stop. */
  readonly subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener);
    return () => {
      this.#listeners.delete(listener);
    };
  };

  /** The access token, for the live feed's first message. */
  token(): string | null {
    return this.#token;
  }

  /** Keeps what a sign-in answered: the user, and the access token for later requests. */
  signedIn(answer: SignedIn): void {
    this.#token = answer.access_token;
    this.#set(answer.user);
  }

  /** Forgets the access token: what the page does once the API has ended the sign-in. */
  signedOut(): void {
    this.#token = null;
    this.#set(null);
  }

  /**
   * Swaps the refresh cookie for a new access token, once for everyone who asks while it is
   * under way. True if still signed in. When the API cannot be reached, nothing is
   * forgotten: the cookie may still be good.
   */
  refresh(): Promise<boolean> {
    this.#refreshing ??= this.#refresh()
      .then(
        (answer) => {
          if (answer === null) this.signedOut();
          else this.signedIn(answer);
          return answer !== null;
        },
        () => false,
      )
      .finally(() => {
        this.#refreshing = null;
      });
    return this.#refreshing;
  }

  /** openapi-fetch middleware: the access token on every request, a refresh on a 401. */
  readonly middleware: Middleware = {
    onRequest: ({ request, id, schemaPath }) => {
      const token = this.#token;
      if (!AS_ANSWERED.has(schemaPath)) this.#sent.set(id, { request: request.clone(), token });
      if (token !== null) request.headers.set("Authorization", `Bearer ${token}`);
      return request;
    },
    onResponse: async ({ response, id, options }) => {
      const sent = this.#sent.get(id);
      this.#sent.delete(id);
      if (sent === undefined || response.status !== 401) return undefined;
      // Unless another request has refreshed since this one was sent, refresh now.
      if (this.#token === sent.token && !(await this.refresh())) return undefined;
      if (this.#token === null) return undefined;
      sent.request.headers.set("Authorization", `Bearer ${this.#token}`);
      const send = options.fetch; // called on its own: a browser's fetch refuses another `this`
      return send(sent.request);
    },
    onError: ({ id }) => {
      this.#sent.delete(id);
    },
  };

  #set(user: Me | null): void {
    this.#user = user;
    for (const listener of this.#listeners) listener();
  }
}

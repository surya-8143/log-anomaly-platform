/**
 * The live feed, /api/ws/live (ADR 0056, 0065): one WebSocket, signed in by its first
 * message, then told what to send. It keeps itself open:
 *
 * - it sends a newer access token a minute before the one it sent expires, refreshing it
 *   first unless the page already has a newer one;
 * - when the socket closes, it connects again after 1, 2, 5, then every 10 seconds, and
 *   after a 4401 (the token was refused) it refreshes the token first;
 * - it stops for good only when the page is signed out, or `stop()` is called.
 *
 * The feed keeps nothing: what was sent while it was away is the page's to fetch through
 * the REST routes, which `onSubscribed(true)` says.
 */
import type { Anomaly, DetectorProgress, IncidentEvent, ParsedLogEvent } from "contracts";
import type { Session } from "@/api/session";

/** What the logs channel lets through; a filter left out or null lets everything. */
export interface LogChannel {
  service?: string[] | null;
  severity?: string[] | null;
  trace_id?: string | null;
}

/** The channels to send; one left out is not sent. */
export interface Channels {
  logs?: LogChannel;
  anomalies?: { service?: string[] | null; kind?: ("window" | "trace")[] | null };
  incidents?: Record<string, never>;
}

/** What the feed passes on to the page. */
export type Frame =
  | { type: "log"; data: ParsedLogEvent }
  | { type: "anomaly"; data: Anomaly }
  | { type: "judged"; data: DetectorProgress }
  | { type: "incident"; data: IncidentEvent }
  | { type: "missed"; count: number };

export type LiveStatus = "connecting" | "live" | "reconnecting" | "signed-out";

/** What a socket tells the feed. */
export interface Handlers {
  opened(): void;
  received(text: string): void;
  closed(code: number): void;
}

/** A socket: the browser's WebSocket, or a test's. */
export interface Connection {
  send(text: string): void;
  close(code?: number): void;
}

export type Open = (url: string, handlers: Handlers) => Connection;

/** The browser's WebSocket. */
export const openWebSocket: Open = (url, handlers) => {
  const socket = new WebSocket(url);
  socket.onopen = () => handlers.opened();
  socket.onmessage = (event: MessageEvent) => {
    if (typeof event.data === "string") handlers.received(event.data);
  };
  socket.onclose = (event: CloseEvent) => handlers.closed(event.code);
  return {
    send: (text) => socket.send(text),
    close: (code) => socket.close(code),
  };
};

/** The feed's address on the page's own website: Vite and nginx forward /api (ADR 0062). */
export function liveUrl(location: Pick<Location, "protocol" | "host">): string {
  return `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/api/ws/live`;
}

export const RENEW_BEFORE_MS = 60_000; // a new token this long before the old one expires
export const RENEW_RETRY_MS = 10_000; // when the API could not be reached to refresh
export const BACKOFF_MS = [1_000, 2_000, 5_000, 10_000]; // between tries to connect again
const NOT_SIGNED_IN = 4401;
const FRAMES = new Set(["log", "anomaly", "judged", "incident", "missed"]);

export interface LiveOptions {
  url: string;
  session: Pick<Session, "token" | "refresh">;
  channels: Channels;
  onFrame(frame: Frame): void;
  onStatus?(status: LiveStatus): void;
  /**
   * The API now sends what the channels ask for: after each connection, and after each
   * change of channels. `again` is true on a connection that follows one that was live:
   * what was sent in between is missing.
   */
  onSubscribed?(again: boolean): void;
  open?: Open;
}

export class LiveFeed {
  readonly #options: LiveOptions;
  readonly #open: Open;
  #channels: Channels;
  #socket: Connection | null = null;
  #ready = false; // signed in on this socket
  #subscribed = false; // this socket's first subscribe answered
  #sent: string | null = null; // the token it sent last
  #renewal: ReturnType<typeof setTimeout> | undefined;
  #retry: ReturnType<typeof setTimeout> | undefined;
  #attempts = 0; // tries to connect since it was last live
  #wasLive = false;
  #stopped = false;
  #status: LiveStatus | null = null;

  constructor(options: LiveOptions) {
    this.#options = options;
    this.#open = options.open ?? openWebSocket;
    this.#channels = options.channels;
  }

  start(): void {
    this.#connect();
  }

  /** Asks for other channels: sent now if signed in, else once it is. */
  setChannels(channels: Channels): void {
    this.#channels = channels;
    if (this.#ready) this.#send({ type: "subscribe", channels });
  }

  stop(): void {
    this.#stopped = true;
    clearTimeout(this.#renewal);
    clearTimeout(this.#retry);
    this.#socket?.close(1000);
    this.#socket = null;
    this.#ready = false;
  }

  #connect(): void {
    this.#ready = false;
    this.#subscribed = false;
    this.#setStatus(this.#wasLive ? "reconnecting" : "connecting");
    const socket: Connection = this.#open(this.#options.url, {
      opened: () => {
        if (socket === this.#socket) this.#signIn();
      },
      received: (text) => {
        if (socket === this.#socket) this.#receive(text);
      },
      closed: (code) => {
        if (socket === this.#socket) void this.#closed(code);
      },
    });
    this.#socket = socket;
  }

  #signIn(): void {
    const token = this.#options.session.token();
    if (token === null) this.#signedOut();
    else this.#sendToken(token);
  }

  #sendToken(token: string): void {
    this.#sent = token;
    this.#send({ type: "auth", token });
  }

  #receive(text: string): void {
    const message = parse(text);
    if (message === null) return;
    switch (message["type"]) {
      case "ready":
        this.#renewAt(Date.parse(String(message["expires_at"])));
        if (!this.#ready) {
          this.#ready = true;
          this.#send({ type: "subscribe", channels: this.#channels });
        }
        return;
      case "subscribed": {
        const again = !this.#subscribed && this.#wasLive;
        this.#subscribed = true;
        this.#wasLive = true;
        this.#attempts = 0;
        this.#setStatus("live");
        this.#options.onSubscribed?.(again);
        return;
      }
      case "error": // a message of ours it could not read: a bug here
        console.warn("live feed:", message["message"]);
        return;
      default:
        if (FRAMES.has(String(message["type"]))) this.#options.onFrame(message as Frame);
    }
  }

  #renewAt(expiresAt: number): void {
    clearTimeout(this.#renewal);
    if (!Number.isFinite(expiresAt)) return; // the API always says; never renew in a loop
    const wait = Math.max(0, expiresAt - RENEW_BEFORE_MS - Date.now());
    this.#renewal = setTimeout(() => void this.#renew(expiresAt), wait);
  }

  async #renew(expiresAt: number): Promise<void> {
    const session = this.#options.session;
    const newer = session.token();
    if (newer !== null && newer !== this.#sent) {
      this.#sendToken(newer); // the page refreshed already
      return;
    }
    const stillSignedIn = await session.refresh();
    if (this.#stopped) return;
    const token = session.token();
    if (token === null) this.#signedOut();
    else if (stillSignedIn) this.#sendToken(token);
    else if (Date.now() + RENEW_RETRY_MS < expiresAt) {
      // The API could not be reached: try again while the token still holds.
      this.#renewal = setTimeout(() => void this.#renew(expiresAt), RENEW_RETRY_MS);
    }
  }

  async #closed(code: number): Promise<void> {
    clearTimeout(this.#renewal);
    this.#socket = null;
    this.#ready = false;
    if (this.#stopped) return;
    this.#setStatus(this.#wasLive ? "reconnecting" : "connecting");
    if (code === NOT_SIGNED_IN) {
      await this.#options.session.refresh();
      if (this.#stopped) return;
      if (this.#options.session.token() === null) {
        this.#signedOut();
        return;
      }
    }
    const wait = BACKOFF_MS[this.#attempts] ?? BACKOFF_MS.at(-1);
    this.#attempts += 1;
    this.#retry = setTimeout(() => this.#connect(), wait);
  }

  #signedOut(): void {
    this.stop();
    this.#setStatus("signed-out");
  }

  #send(message: object): void {
    this.#socket?.send(JSON.stringify(message));
  }

  #setStatus(status: LiveStatus): void {
    if (status === this.#status) return;
    this.#status = status;
    this.#options.onStatus?.(status);
  }
}

function parse(text: string): Record<string, unknown> | null {
  try {
    const value: unknown = JSON.parse(text);
    return typeof value === "object" && value !== null && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

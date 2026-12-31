/**
 * The live feed, from the recording (ADR 0111): what `new WebSocket("/api/ws/live")` gives the
 * page. It speaks the feed's protocol (ADR 0056: auth, ready, subscribe, subscribed) and then
 * sends each recorded line when its moment is played. After a jump it sends the lines between
 * at once, so the page has them all. The pages subscribe to the lines only.
 */
import type { LogChannel } from "@/live/socket";
import type { Player } from "./player";
import type { At, Line, Recording } from "./recording";

const EVERY_MS = 100; // how often it looks whether lines are due
const DAY_MS = 86_400_000;

interface Message {
  type: string;
  channels?: { logs?: LogChannel | null };
}

/** The part of a WebSocket that the page uses (src/live/socket.ts). */
export class ReplaySocket {
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  readonly #lines: readonly At<Line>[];
  readonly #player: Player;
  #channel: LogChannel | null = null;
  #sent = 0; // how many of the recording's lines are behind it
  #timer: ReturnType<typeof setInterval> | undefined;

  constructor(recording: Pick<Recording, "lines">, player: Player) {
    this.#lines = recording.lines;
    this.#player = player;
    setTimeout(() => this.onopen?.(), 0); // the page sets its handlers first
  }

  send(text: string): void {
    const message = JSON.parse(text) as Message;
    if (message.type === "auth")
      this.#give({
        type: "ready",
        user: "demo",
        role: "viewer",
        // Later than anybody watches: the page would ask for a new token before it.
        expires_at: new Date(this.#player.now() + DAY_MS).toISOString(),
      });
    if (message.type === "subscribe") {
      this.#channel = message.channels?.logs ?? null;
      this.#give({ type: "subscribed", channels: message.channels });
      if (this.#timer !== undefined) return;
      this.#sent = this.#due(); // what came before is the page's to ask for
      this.#timer = setInterval(() => this.#pass(), EVERY_MS);
    }
  }

  close(): void {
    clearInterval(this.#timer);
    this.#channel = null;
  }

  /** How many lines had come by the moment that is played. */
  #due(): number {
    const now = this.#player.now();
    const later = this.#lines.findIndex(([at]) => Date.parse(at) > now);
    return later === -1 ? this.#lines.length : later;
  }

  #pass(): void {
    const due = this.#due();
    for (const [, line] of this.#lines.slice(this.#sent, due))
      if (this.#wanted(line)) this.#give({ type: "log", data: line });
    this.#sent = due;
  }

  #wanted(line: Line): boolean {
    const channel = this.#channel;
    if (channel === null) return false;
    return (
      (channel.service?.includes(line.service) ?? true) &&
      (channel.severity?.includes(line.severity ?? "") ?? true) &&
      (channel.trace_id == null || channel.trace_id === line.trace_id)
    );
  }

  /** Never while the page is still in its call: a socket answers later. */
  #give(message: object): void {
    const data = JSON.stringify(message);
    queueMicrotask(() => this.onmessage?.(new MessageEvent("message", { data })));
  }
}

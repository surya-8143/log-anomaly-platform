/**
 * Puts the recording in the place of platform-api (ADR 0111): the page's fetch, WebSocket and
 * clock. The dashboard's own code is loaded after this and is the same as everywhere, so what
 * a visitor sees is the real dashboard.
 */
import { Answers } from "./answers";
import type { Player } from "./player";
import type { Recording } from "./recording";
import { ReplaySocket } from "./socket";

/** What the page takes from the browser, and gets from the recording instead. */
export interface Browser {
  fetch: typeof globalThis.fetch;
  WebSocket: typeof globalThis.WebSocket;
  Date: Pick<DateConstructor, "now">;
}

export function install(
  recording: Recording,
  player: Player,
  browser: Browser = globalThis,
  origin: string = location.origin,
): void {
  const answers = new Answers(recording, player);
  const real = browser.fetch.bind(globalThis);
  browser.fetch = (input, init) => {
    const request = new Request(input instanceof URL ? input.href : input, init);
    const { origin: to, pathname } = new URL(request.url);
    return to === origin && pathname.startsWith("/api/") ? answers.to(request) : real(request);
  };
  browser.WebSocket = class extends ReplaySocket {
    constructor() {
      super(recording, player);
    }
  } as unknown as typeof WebSocket;
  browser.Date.now = player.now;
}

// ------------------------------------------------------------------ after a reload
const KEY = "replay";

/** Goes on where this tab was before a reload, and keeps the place for the next one. */
export function keepPlace(player: Player, recording: Recording, tab: Window = window): void {
  try {
    const kept = tab.sessionStorage.getItem(KEY)?.split(" ") ?? [];
    if (kept[0] === recording.start && Number.isFinite(Number(kept[1])))
      player.jump(Number(kept[1]));
  } catch {
    // storage refused: from the start
  }
  tab.addEventListener("pagehide", () => {
    try {
      tab.sessionStorage.setItem(KEY, `${recording.start} ${player.now()}`);
    } catch {
      // the same
    }
  });
}

const REFRESH_MS = 5_000;

/**
 * Tells the page that the reader has come back to it, which makes it ask again for what is
 * older than ten seconds (TanStack Query). On its own it asks every half minute, which suits
 * a day's work better than a recording of ten minutes, and would not notice a jump.
 */
export function keepFresh(player: Player, tab: Window = window): void {
  const refresh = () => tab.dispatchEvent(new Event("visibilitychange"));
  player.subscribe(refresh);
  tab.setInterval(refresh, REFRESH_MS);
}

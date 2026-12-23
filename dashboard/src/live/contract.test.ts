/**
 * The dashboard's side of the message contracts (ADR 0027, 0078), as contracts/parties.json
 * names it: it reads the live feed's frames, which platform-api makes of the messages it
 * reads from Kafka. Every valid example of a framed message must reach the page as it was
 * sent, and what the pages work out from it must be a number, never NaN.
 *
 * Live Logs draws every valid line too (pages/live-logs.test.tsx).
 */
import { describe, expect, it } from "vitest";
import { later, liveSignOf } from "@/pages/chaos-lab-data";
import { instant } from "@/pages/live-logs-data";
import { framedExamples, parties } from "@/test/contracts";
import { LiveFeed, type Frame, type Handlers } from "./socket";

const PARTY = "dashboard";

/** The numbers the pages work out from each frame type's data. */
const WORKED_OUT: Record<string, (frame: Frame) => number[]> = {
  log: (frame) => (frame.type === "log" ? [instant(frame.data.time)] : []),
  anomaly: (frame) => {
    if (frame.type !== "anomaly") return [];
    const sign = liveSignOf(frame.data);
    return [sign.start, sign.end, sign.detectedAt];
  },
  judged: (frame) =>
    frame.type === "judged" ? [Date.parse(later(null, frame.data.judged_until)!)] : [],
  incident: () => [], // the Chaos Lab asks the API again; it reads nothing in the frame
};

/** A live feed, signed in and subscribed; `say` is a frame from the API. */
function subscribed(frames: Frame[]) {
  let handlers: Handlers | undefined;
  const feed = new LiveFeed({
    url: "ws://localhost/api/ws/live",
    session: { token: () => "token", refresh: () => Promise.resolve(true) },
    channels: { logs: {}, anomalies: {}, incidents: {} },
    onFrame: (frame) => frames.push(frame),
    open: (_url, given) => {
      handlers = given;
      return { send: () => undefined, close: () => undefined };
    },
  });
  feed.start();
  const say = (message: object) => handlers!.received(JSON.stringify(message));
  handlers!.opened();
  say({ type: "ready", expires_at: new Date(Date.now() + 900_000).toISOString() });
  say({ type: "subscribed", channels: {} });
  return { say, stop: () => feed.stop() };
}

describe("the dashboard's side of the message contracts", () => {
  it("is the table's reader of the live feed's frames", () => {
    expect(parties.frames.readers).toContain(PARTY);
    const types = Object.values(parties.messages).flatMap((c) => (c.frame ? [c.frame] : []));
    expect(Object.keys(WORKED_OUT).sort()).toEqual(types.sort());
  });

  it.each(framedExamples().map((e) => [`${e.schema}/${e.name}`, e.frame] as const))(
    "passes %s on to the page as it was sent",
    (_name, frame) => {
      const frames: Frame[] = [];
      const feed = subscribed(frames);
      feed.say(frame);
      feed.stop();

      expect(frames).toEqual([frame]);
      for (const number of WORKED_OUT[frame.type]!(frame)) expect(number).not.toBeNaN();
    },
  );
});

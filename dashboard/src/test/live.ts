import { ws } from "msw/ws";
import { server } from "./server";

// One for the file: each link listens to the other tabs' broadcasts for good.
const feed = ws.link(new URL("/api/ws/live", location.origin.replace(/^http/, "ws")).href);

/**
 * The live feed (/api/ws/live, ADR 0056), faked: it answers `auth` with `ready` and
 * `subscribe` with `subscribed`, keeps what the page sent, and `send` pushes a frame to
 * every page connected.
 */
export function liveFeed() {
  const received: Record<string, unknown>[] = [];
  server.use(
    feed.addEventListener("connection", ({ client }) => {
      client.addEventListener("message", (event) => {
        const message = JSON.parse(String(event.data)) as Record<string, unknown>;
        received.push(message);
        if (message["type"] === "auth")
          client.send(
            JSON.stringify({
              type: "ready",
              expires_at: new Date(Date.now() + 3_600_000).toISOString(),
            }),
          );
        if (message["type"] === "subscribe")
          client.send(JSON.stringify({ type: "subscribed", channels: message["channels"] }));
      });
    }),
  );
  return { received, send: (frame: object) => feed.broadcast(JSON.stringify(frame)) };
}

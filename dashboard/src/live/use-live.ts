import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useApi } from "@/api/context";
import { LiveFeed, liveUrl, type Channels, type Frame, type LiveStatus } from "./socket";

/**
 * The live feed for one page (ADR 0065): opened when the page is drawn, closed when it
 * goes. A change of `channels` is sent on the socket that is open. The handlers are read
 * when a frame comes, so they may change at every draw.
 */
export function useLive(
  channels: Channels,
  onFrame: (frame: Frame) => void,
  onSubscribed: (again: boolean) => void,
): LiveStatus {
  const { session } = useApi();
  const [status, setStatus] = useState<LiveStatus>("connecting");
  const wanted = JSON.stringify(channels);
  const latest = useRef({ wanted, onFrame, onSubscribed });
  const feed = useRef<LiveFeed | null>(null);

  useLayoutEffect(() => {
    latest.current = { wanted, onFrame, onSubscribed };
  });

  useEffect(() => {
    const live = new LiveFeed({
      url: liveUrl(window.location),
      session,
      channels: JSON.parse(latest.current.wanted) as Channels,
      onFrame: (frame) => latest.current.onFrame(frame),
      onSubscribed: (again) => latest.current.onSubscribed(again),
      onStatus: setStatus,
    });
    feed.current = live;
    live.start();
    return () => {
      live.stop();
      feed.current = null;
    };
  }, [session]);

  useEffect(() => {
    feed.current?.setChannels(JSON.parse(wanted) as Channels);
  }, [wanted]);

  return status;
}

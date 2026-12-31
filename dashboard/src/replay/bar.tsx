import { ExternalLink, RotateCcw, SkipForward } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { clock } from "@/charts/format";
import { Button } from "@/components/ui/button";
import type { Player } from "./player";
import { partAt, skip, words, type Story } from "./story";

export const REPOSITORY = "https://github.com/surya-8143/log-anomaly-platform";

const DAY = new Intl.DateTimeFormat(undefined, { dateStyle: "long" });

/**
 * The bar under the page (ADR 0111): it says that all of this is a recording, of which day,
 * and what is happening in it, and jumps to the next part. `open` goes to a page of the
 * dashboard, `again` starts the recording from its beginning.
 */
export function Bar({
  player,
  story,
  open,
  again,
}: {
  player: Player;
  story: Story | null;
  open: (path: string) => void;
  again: () => void;
}) {
  const [now, setNow] = useState(player.now);
  useEffect(() => {
    const read = () => setNow(player.now());
    const timer = setInterval(read, 250);
    const stop = player.subscribe(read);
    return () => {
      clearInterval(timer);
      stop();
    };
  }, [player]);

  // How high the bar is, which depends on its words: the sidebar leaves that much (replay.css).
  const bar = useRef<HTMLElement>(null);
  useEffect(() => {
    const { current } = bar;
    if (current === null) return;
    const observer = new ResizeObserver(() =>
      document.documentElement.style.setProperty("--bar", `${current.offsetHeight}px`),
    );
    observer.observe(current);
    return () => observer.disconnect();
  }, []);

  const part = story === null ? null : partAt(story, now);
  const next = story === null || part === null ? null : skip(story, part);
  const over = now >= player.end;

  return (
    <aside
      ref={bar}
      aria-label="The recording"
      className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t bg-background px-4 py-2 text-sm text-foreground shadow-[0_-4px_12px_rgb(0_0_0/0.06)]"
    >
      <p className="font-medium">
        Recording of {DAY.format(new Date(player.start))},{" "}
        <span className="tabular-nums">{clock(new Date(now))}</span>
      </p>
      <p role="status" className="min-w-60 flex-1 text-muted-foreground">
        {story !== null && part !== null && words(story, part)}
        {over && " The recording ends here."}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        {story !== null && (part === "found" || part === "closed") && (
          <Button size="sm" onClick={() => open(`/incidents/${story.incident}`)}>
            See the incident
          </Button>
        )}
        {next !== null && (
          <Button
            size="sm"
            variant={part === "found" ? "outline" : "default"}
            onClick={() => player.jump(next.to)}
          >
            <SkipForward aria-hidden />
            {next.label}
          </Button>
        )}
        {(next === null || over) && (
          <Button size="sm" variant="outline" onClick={again}>
            <RotateCcw aria-hidden />
            Play it again
          </Button>
        )}
        <Button size="sm" variant="ghost" asChild>
          <a href={REPOSITORY} target="_blank" rel="noreferrer">
            About
            <ExternalLink aria-hidden />
          </a>
        </Button>
      </div>
    </aside>
  );
}

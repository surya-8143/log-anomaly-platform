import { useQuery } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { LoaderCircle, Pause, Play, X } from "lucide-react";
import {
  Fragment,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  type KeyboardEvent,
  type ReactNode,
  type Ref,
} from "react";
import { useSearchParams } from "react-router";
import { ApiError, answer } from "@/api/client";
import { useApi } from "@/api/context";
import { inOrder } from "@/charts/colors";
import { precise } from "@/charts/format";
import { LiveState } from "@/components/live-state";
import { LogLevel } from "@/components/log-level";
import { ServiceName } from "@/components/service-name";
import { Status } from "@/components/status";
import { TraceLink } from "@/components/trace-link";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { Frame } from "@/live/socket";
import { useLive } from "@/live/use-live";
import {
  EMPTY,
  MAX_LINES,
  SEVERITIES,
  channelsOf,
  filterOf,
  isMoveKey,
  moveTo,
  newest,
  paramsOf,
  queryOf,
  reduce,
  shows,
  type Entry,
  type Filter,
  type Line,
} from "./live-logs-data";
import { shortName } from "./overview-data";

const FLUSH_MS = 250; // the feed's lines are drawn together, four times a second at most
const ROW = 32; // px: a line's row, closed
const COUNT = new Intl.NumberFormat("en-US");

/**
 * The lines the shop's services write, as they write them (PLAN 7.2, ADR 0065): the
 * newest from /api/logs, then the live feed's, newest at the bottom. The filter lives in
 * the address, so a view can be linked to.
 */
export function LiveLogs() {
  const { api } = useApi();
  const [params, setParams] = useSearchParams();
  const filter = useMemo(() => filterOf(params), [params]);
  const setFilter = (next: Filter) => setParams(paramsOf(next), { replace: true });
  const [stream, dispatch] = useReducer(reduce, EMPTY);

  const health = useQuery({
    queryKey: ["health"],
    queryFn: () => answer(api.GET("/api/health")),
    refetchInterval: 30_000,
  });
  const services = inOrder([
    ...(health.data?.services.map((s) => s.service) ?? []),
    ...(filter.service === null ? [] : [filter.service]),
  ]);

  // What the history loads read when they finish, not when they start.
  const now = useRef({ stream, filter, generation: 0 });
  useLayoutEffect(() => {
    now.current.stream = stream;
    now.current.filter = filter;
  });

  // The feed and the API filter by service and level: when those change, start again.
  const channels = channelsOf(filter);
  const asked = JSON.stringify(channels);
  useEffect(() => {
    now.current.generation += 1;
    dispatch({ type: "reset" });
  }, [asked]);

  /** The newest lines, or a gap's: those since the newest line here. */
  const load = useCallback(
    async (gap: boolean) => {
      const generation = now.current.generation;
      const since = gap ? newest(now.current.stream) : null;
      try {
        const page = await answer(
          api.GET("/api/logs", { params: { query: queryOf(now.current.filter, since) } }),
        );
        if (generation === now.current.generation) {
          dispatch({ type: "history", lines: page.items, more: page.next !== null, since });
        }
      } catch (error) {
        if (generation === now.current.generation) {
          const why = error instanceof ApiError ? error.message : "the API cannot be reached";
          dispatch({ type: "notice", text: `The history could not be read: ${why}.` });
        }
      }
    },
    [api],
  );

  // The feed's lines wait here and are drawn together.
  const pending = useRef<Line[]>([]);
  useEffect(() => {
    const timer = setInterval(() => {
      if (pending.current.length === 0) return;
      const lines = pending.current;
      pending.current = [];
      dispatch({ type: "arrive", lines });
    }, FLUSH_MS);
    return () => clearInterval(timer);
  }, []);

  const status = useLive(
    channels,
    (frame: Frame) => {
      if (frame.type === "log") pending.current.push(frame.data);
      else if (frame.type === "missed") void load(true); // the page fell behind: fetch the gap
    },
    (again) => void load(again),
  );

  const visible = useMemo(
    () => stream.lines.filter((entry) => shows(entry.line, filter)),
    [stream.lines, filter],
  );

  return (
    <section className="flex flex-col gap-4">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">Live Logs</h1>
          <p className="text-sm text-muted-foreground">
            The lines the shop&apos;s services write, newest at the bottom. Scroll up or pause to
            read; the new lines wait.
          </p>
        </div>
        <div className="flex items-center gap-3">
          <LiveState status={status} paused={stream.paused !== null} />
          {stream.paused === null ? (
            <Button
              variant="outline"
              size="sm"
              onClick={() => dispatch({ type: "pause", why: "button" })}
            >
              <Pause aria-hidden /> Pause
            </Button>
          ) : (
            <Button size="sm" onClick={() => dispatch({ type: "resume" })}>
              <Play aria-hidden /> Resume
              {stream.held.length > 0 && ` (${COUNT.format(stream.held.length)} new)`}
            </Button>
          )}
        </div>
      </header>

      <Filters filter={filter} services={services} onChange={setFilter} />

      {stream.notices.length > 0 && (
        <ul className="flex flex-col gap-2">
          {stream.notices.map((n) => (
            <li
              key={n.id}
              role="status"
              className="flex items-start justify-between gap-3 rounded-md border px-3 py-2 text-sm"
            >
              <Status level="warning" label={n.text} />
              <Button
                variant="ghost"
                size="icon-xs"
                aria-label="Dismiss"
                onClick={() => dispatch({ type: "dismiss", id: n.id })}
              >
                <X aria-hidden />
              </Button>
            </li>
          ))}
        </ul>
      )}

      <Lines
        visible={visible}
        following={stream.paused === null}
        onPause={() => dispatch({ type: "pause", why: "scroll" })}
        onRead={() => dispatch({ type: "pause", why: "button" })}
        onBottom={() => {
          if (now.current.stream.paused === "scroll") dispatch({ type: "resume" });
        }}
        empty={
          stream.lines.length === 0 ? (
            status === "live" ? (
              "No lines yet. The shop writes some every second while it runs."
            ) : (
              <span className="inline-flex items-center gap-2">
                <LoaderCircle className="size-4 animate-spin" aria-hidden /> Connecting to the live
                feed…
              </span>
            )
          ) : (
            "No line here has that text."
          )
        }
      />
      <p className="text-xs text-muted-foreground">
        {COUNT.format(visible.length)} of the {COUNT.format(stream.lines.length)} lines kept here;
        the newest {COUNT.format(MAX_LINES)} are kept.{" "}
        <span id="lines-keys">
          In the list, ↑ and ↓ move between the lines, Home and End to the first and the last, and
          Enter opens one.
        </span>
      </p>
    </section>
  );
}

function Filters({
  filter,
  services,
  onChange,
}: {
  filter: Filter;
  services: string[];
  onChange: (filter: Filter) => void;
}) {
  const toggle = (level: (typeof SEVERITIES)[number]) =>
    onChange({
      ...filter,
      levels: filter.levels.includes(level)
        ? filter.levels.filter((l) => l !== level)
        : SEVERITIES.filter((l) => l === level || filter.levels.includes(l)),
    });
  return (
    <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
      <div role="group" aria-label="Service" className="flex flex-wrap gap-1">
        {[null, ...services].map((service) => (
          <Button
            key={service ?? "all"}
            size="sm"
            variant={filter.service === service ? "secondary" : "ghost"}
            aria-pressed={filter.service === service}
            onClick={() => onChange({ ...filter, service })}
          >
            {service === null ? "All services" : shortName(service)}
          </Button>
        ))}
      </div>
      <div role="group" aria-label="Levels" className="flex flex-wrap gap-1">
        {SEVERITIES.map((level) => (
          <Button
            key={level}
            size="sm"
            variant={filter.levels.includes(level) ? "secondary" : "ghost"}
            aria-pressed={filter.levels.includes(level)}
            onClick={() => toggle(level)}
          >
            {level}
          </Button>
        ))}
      </div>
      <Input
        type="search"
        aria-label="Find in these lines"
        placeholder="Find in these lines"
        className="h-8 w-56"
        value={filter.find}
        onChange={(event) => onChange({ ...filter, find: event.target.value })}
      />
    </div>
  );
}

function Lines({
  visible,
  following,
  onPause,
  onRead,
  onBottom,
  empty,
}: {
  visible: readonly Entry[];
  following: boolean;
  onPause: () => void; // scrolled up: it follows again at the bottom
  onRead: () => void; // a line opened: it waits for Resume
  onBottom: () => void;
  empty: ReactNode;
}) {
  const box = useRef<HTMLDivElement>(null);
  const top = useRef(0);
  const [opened, setOpened] = useReducer(
    (open: string | null, id: string) => (open === id ? null : id),
    null,
  );
  const virtual = useVirtualizer({
    count: visible.length,
    getScrollElement: () => box.current,
    estimateSize: () => ROW,
    overscan: 12,
    getItemKey: (i) => visible[i]?.line.event_id ?? i,
  });

  useEffect(() => {
    if (following && visible.length > 0)
      virtual.scrollToIndex(visible.length - 1, { align: "end" });
  }, [following, visible, virtual]);

  // One Tab stop for the list: the arrow keys move between its lines (ADR 0070).
  const wanted = useRef<number | null>(null);
  const focusWanted = useCallback(() => {
    const i = wanted.current;
    if (i === null) return;
    const row = box.current?.querySelector<HTMLElement>(
      `[data-index="${i}"] button[aria-expanded]`,
    );
    if (row) {
      row.focus({ preventScroll: true });
      wanted.current = null;
    }
  }, []);
  useLayoutEffect(focusWanted); // a line out of view is drawn after the scroll
  const move = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape" && event.target !== box.current) {
      box.current?.focus();
      return;
    }
    if (!isMoveKey(event.key) || event.altKey || event.ctrlKey || event.metaKey) return;
    const row = (event.target as HTMLElement).closest<HTMLElement>("[data-index]");
    const at = row === null || event.target === box.current ? null : Number(row.dataset["index"]);
    const top = box.current?.scrollTop ?? 0;
    const bottom = top + (box.current?.clientHeight ?? 0);
    const drawn = virtual.getVirtualItems();
    const inView = {
      first: drawn.find((item) => item.end > top)?.index ?? 0,
      last: drawn.findLast((item) => item.start < bottom)?.index ?? visible.length - 1,
    };
    const next = moveTo(event.key, at, visible.length, inView);
    event.preventDefault(); // not the list's own scroll
    if (next === null) return;
    if (following) onRead(); // the line would scroll away under the new ones
    wanted.current = next;
    virtual.scrollToIndex(next, { align: "auto" });
    focusWanted();
  };

  const scrolled = () => {
    const el = box.current;
    if (el === null) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < ROW / 2;
    if (el.scrollTop < top.current - 1 && !atBottom)
      onPause(); // up, by the reader
    else if (atBottom) onBottom();
    top.current = el.scrollTop;
  };

  return (
    <div
      ref={box}
      onScroll={scrolled}
      onKeyDown={move}
      role="log"
      aria-live="off"
      aria-label="Log lines, oldest first"
      aria-describedby="lines-keys"
      tabIndex={0}
      className="@container h-[calc(100vh-13rem)] min-h-72 overflow-auto rounded-xl border bg-card font-mono text-xs focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none"
    >
      {visible.length === 0 ? (
        <p className="p-4 font-sans text-sm text-muted-foreground">{empty}</p>
      ) : (
        <div className="relative w-full" style={{ height: virtual.getTotalSize() }}>
          {virtual.getVirtualItems().map((item) => {
            const entry = visible[item.index];
            if (entry === undefined) return null;
            return (
              <Row
                key={item.key}
                ref={virtual.measureElement}
                index={item.index}
                start={item.start}
                line={entry.line}
                open={opened === entry.line.event_id}
                onToggle={() => {
                  // An opened line would scroll away under the new ones: wait while it is read.
                  if (opened !== entry.line.event_id) onRead();
                  setOpened(entry.line.event_id);
                }}
              />
            );
          })}
        </div>
      )}
    </div>
  );
}

function Row({
  ref,
  index,
  start,
  line,
  open,
  onToggle,
}: {
  ref: Ref<HTMLDivElement>;
  index: number;
  start: number;
  line: Line;
  open: boolean;
  onToggle: () => void;
}) {
  return (
    <div
      ref={ref}
      data-index={index}
      className="absolute top-0 left-0 w-full border-b px-3"
      style={{ transform: `translateY(${start}px)` }}
    >
      <div className="flex min-h-8 items-stretch gap-3">
        <button
          type="button"
          tabIndex={-1}
          aria-expanded={open}
          onClick={onToggle}
          className="grid min-w-0 flex-1 grid-cols-[6.5rem_5.5rem_minmax(0,1fr)] content-center items-center gap-x-2 gap-y-0.5 rounded-sm py-1.5 text-left outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50 @md:grid-cols-[6.5rem_5.5rem_3.5rem_minmax(0,1fr)] @md:py-0 @3xl:grid-cols-[6.5rem_7.5rem_4.5rem_minmax(0,1fr)] @3xl:gap-x-3"
        >
          <time dateTime={line.time} className="text-muted-foreground tabular-nums">
            {precise(new Date(line.time))}
          </time>
          <ServiceName service={line.service} />
          <LogLevel severity={line.severity} />
          <span className="col-span-full truncate @md:col-span-1">{line.message}</span>
        </button>
        {line.trace_id !== null && (
          <TraceLink
            traceId={line.trace_id}
            className="hidden shrink-0 self-center text-muted-foreground underline-offset-2 hover:text-foreground hover:underline @xl:inline"
            label={`The trace ${line.trace_id}: its lines in every service`}
            tabIndex={-1} // the keyboard's way is the opened line's link
          >
            trace {line.trace_id.slice(0, 8)}
          </TraceLink>
        )}
      </div>
      {open && <Details line={line} />}
    </div>
  );
}

function Details({ line }: { line: Line }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    box.current?.scrollIntoView({ block: "nearest" }); // the last lines open below the fold
  }, []);
  const fields: [string, string][] = [
    ["Message", line.message],
    ["Template", line.template ? `#${line.template_id}  ${line.template}` : `#${line.template_id}`],
    ...Object.entries(line.attributes).map(([key, value]): [string, string] => [
      key,
      typeof value === "string" ? value : JSON.stringify(value),
    ]),
    ["Service", line.service],
    ["Time", line.time],
    ["Span", line.span_id ?? "none"],
    ["Event ID", line.event_id],
  ];
  return (
    <div ref={box} className="pb-3 @xl:pl-[7.25rem]">
      <dl className="grid grid-cols-[6.5rem_minmax(0,1fr)] gap-x-3 gap-y-1 @xl:grid-cols-[8rem_minmax(0,1fr)]">
        {fields.map(([key, value], i) => (
          <Fragment key={`${i}-${key}`}>
            <dt className="text-muted-foreground">{key}</dt>
            <dd className="break-all whitespace-pre-wrap">{value}</dd>
          </Fragment>
        ))}
      </dl>
      {line.trace_id !== null && (
        <TraceLink
          traceId={line.trace_id}
          className="mt-2 inline-block font-sans text-sm underline underline-offset-2"
        >
          Every line of this trace, in every service
        </TraceLink>
      )}
    </div>
  );
}

/**
 * A timeline drawn in SVG (ADR 0066), to the dataviz rules as the time chart is (ADR
 * 0064): a lane for each thing, named at its left; spans as bars 2px apart, moments as 8px
 * marks ringed in the surface colour; a hairline grid; a tooltip for the item under the
 * pointer, and from the keyboard, item by item in time order. Every item is also in the
 * chart's table (TimelineTable).
 */
import { scaleTime } from "d3-scale";
import { useId, useMemo, useState, type KeyboardEvent } from "react";
import { precise, ticksWritten, underAMinute } from "./format";
import {
  barOf,
  inTimeOrder,
  isMoment,
  rise,
  labelFits,
  tickCount,
  type Lane,
  type Placed,
} from "./timeline";
import { useWidth } from "./use-width";

const MARGIN = { top: 8, bottom: 28, right: 16 };
const GUTTER = 96; // the lanes' names
const LANE = 36;
const BAR = 12;
const LINE = 4;
const HIT = 12; // a hit target is at least this wide, and as tall as its lane
const TOOLTIP = 248;

export function TimelineChart({
  label,
  lanes,
  domain,
}: {
  label: string; // what the chart shows, for screen readers
  lanes: readonly Lane[];
  domain: readonly [number, number];
}) {
  const [box, width] = useWidth<HTMLDivElement>();
  const [at, setAt] = useState<number | null>(null); // the index, into `order`, shown
  const order = useMemo(() => inTimeOrder(lanes), [lanes]);
  const hatch = `hatch-${useId().replace(/[^\w-]/g, "")}`;

  const plotWidth = Math.max(0, width - GUTTER - MARGIN.right);
  const height = lanes.length * LANE;
  const x = scaleTime()
    .domain([new Date(domain[0]), new Date(domain[1])])
    .range([0, plotWidth]);
  const rough = x.ticks(tickCount(plotWidth, false));
  const xTicks = underAMinute(rough) ? x.ticks(tickCount(plotWidth, true)) : rough;
  const written = ticksWritten(xTicks);
  const xOf = (t: number) => x(new Date(t));
  const middle = (lane: number) => lane * LANE + LANE / 2;
  const yOf = ({ lane, item }: Placed) => {
    const of = lanes[lane];
    return middle(lane) + (of === undefined ? 0 : rise(of, item));
  };

  const shown = at === null ? undefined : order[at];
  // Spans first, moments over them; the hit targets in the same order, so a mark wins.
  const drawn = [
    ...order.map((placed, i) => ({ placed, i })).filter(({ placed }) => !isMoment(placed.item)),
    ...order.map((placed, i) => ({ placed, i })).filter(({ placed }) => isMoment(placed.item)),
  ];

  function key(event: KeyboardEvent<HTMLDivElement>) {
    if (order.length === 0) return;
    const latest = order.length - 1;
    const moves: Record<string, (i: number) => number> = {
      ArrowLeft: (i) => Math.max(0, i - 1),
      ArrowRight: (i) => Math.min(latest, i + 1),
      Home: () => 0,
      End: () => latest,
    };
    const move = moves[event.key];
    if (move !== undefined) {
      event.preventDefault();
      setAt((i) => move(i ?? 0));
    } else if (event.key === "Escape") {
      setAt(null);
    }
  }

  return (
    <div
      ref={box}
      className="relative rounded-md outline-none focus-visible:ring-2 focus-visible:ring-ring"
      style={{ height: height + MARGIN.top + MARGIN.bottom }}
      tabIndex={0}
      role="group"
      aria-label={`${label}. Arrow keys move through what happened, in time order; the table has all of it.`}
      onKeyDown={key}
      onFocus={() => setAt((i) => i ?? (order.length > 0 ? 0 : null))}
      onBlur={() => setAt(null)}
      onPointerLeave={() => setAt(null)}
    >
      {width > 0 && (
        <svg width={width} height={height + MARGIN.top + MARGIN.bottom} aria-hidden>
          <defs>
            <pattern
              id={hatch}
              width={6}
              height={6}
              patternUnits="userSpaceOnUse"
              patternTransform="rotate(45)"
            >
              <line x1={0} y1={0} x2={0} y2={6} stroke="var(--chart-reference)" strokeWidth={2} />
            </pattern>
          </defs>
          <g transform={`translate(0,${MARGIN.top})`}>
            {lanes.map((lane, i) => (
              <g key={lane.id}>
                {i > 0 && (
                  <line
                    x1={0}
                    x2={GUTTER + plotWidth}
                    y1={i * LANE}
                    y2={i * LANE}
                    stroke="var(--chart-grid)"
                  />
                )}
                <text
                  x={GUTTER - 10}
                  y={middle(i)}
                  dy="0.32em"
                  textAnchor="end"
                  className="fill-foreground text-[11px]"
                >
                  {lane.name}
                </text>
              </g>
            ))}
          </g>
          <g transform={`translate(${GUTTER},${MARGIN.top})`}>
            {xTicks.map((tick) => (
              <g key={tick.getTime()}>
                <line x1={x(tick)} x2={x(tick)} y1={0} y2={height} stroke="var(--chart-grid)" />
                <text
                  x={x(tick)}
                  y={height + 18}
                  textAnchor="middle"
                  className="fill-muted-foreground text-[11px] tabular-nums"
                >
                  {labelFits(x(tick), written(tick), plotWidth) ? written(tick) : null}
                </text>
              </g>
            ))}
            <line x1={0} x2={plotWidth} y1={height} y2={height} stroke="var(--chart-axis)" />
            {drawn.map(({ placed }) => (
              <Mark key={placed.item.id} placed={placed} xOf={xOf} y={yOf(placed)} hatch={hatch} />
            ))}
            {shown !== undefined && <Ring placed={shown} xOf={xOf} y={yOf(shown)} />}
            {drawn.map(({ placed, i }) => {
              const x0 = xOf(placed.item.start);
              const x1 = isMoment(placed.item) ? x0 : xOf(placed.item.end);
              const left = Math.min(x0, (x0 + x1) / 2 - HIT / 2);
              return (
                <rect
                  key={placed.item.id}
                  x={left}
                  y={placed.lane * LANE}
                  width={Math.max(HIT, x1 - x0)}
                  height={LANE}
                  fill="transparent"
                  onPointerEnter={() => setAt(i)}
                />
              );
            })}
          </g>
        </svg>
      )}
      {shown !== undefined && (
        <div
          role="status"
          className="pointer-events-none absolute z-10 rounded-md border bg-popover px-3 py-2 text-xs text-popover-foreground shadow-md"
          style={{
            width: TOOLTIP,
            top: MARGIN.top + (shown.lane + 1) * LANE,
            left: Math.max(0, Math.min(GUTTER + xOf(shown.item.start) - 12, width - TOOLTIP)),
          }}
        >
          <p className="font-semibold">{shown.item.title}</p>
          <ul className="mt-1 flex flex-col gap-0.5 text-muted-foreground">
            {shown.item.lines.map((line, i) => (
              <li key={`${i}-${line}`}>{line}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function Mark({
  placed: { item },
  xOf,
  y,
  hatch,
}: {
  placed: Placed;
  xOf: (t: number) => number;
  y: number;
  hatch: string;
}) {
  const x0 = xOf(item.start);
  if (item.shape === "dot") {
    return <circle cx={x0} cy={y} r={4} fill={item.color} stroke="var(--card)" strokeWidth={2} />;
  }
  if (item.shape === "diamond") {
    return (
      <rect
        x={x0 - 4.5}
        y={y - 4.5}
        width={9}
        height={9}
        transform={`rotate(45 ${x0} ${y})`}
        fill={item.color}
        stroke="var(--card)"
        strokeWidth={2}
      />
    );
  }
  const tall = item.shape === "line" ? LINE : BAR;
  const bar = barOf(x0, xOf(item.end));
  return (
    <rect
      x={bar.x}
      y={y - tall / 2}
      width={bar.width}
      height={tall}
      rx={Math.min(tall / 2, 4, bar.width / 2)}
      fill={item.shape === "margin" ? `url(#${hatch})` : item.color}
      stroke={item.shape === "margin" ? "var(--chart-reference)" : "none"}
      strokeWidth={1}
    />
  );
}

/** The ring round the item the tooltip is about. */
function Ring({
  placed: { item },
  xOf,
  y,
}: {
  placed: Placed;
  xOf: (t: number) => number;
  y: number;
}) {
  const x0 = xOf(item.start);
  if (isMoment(item)) {
    return <circle cx={x0} cy={y} r={8} fill="none" stroke="var(--foreground)" strokeWidth={1.5} />;
  }
  const bar = barOf(x0, xOf(item.end));
  return (
    <rect
      x={bar.x - 3}
      y={y - BAR / 2 - 3}
      width={bar.width + 6}
      height={BAR + 6}
      rx={5}
      fill="none"
      stroke="var(--foreground)"
      strokeWidth={1.5}
    />
  );
}

/** The timeline as a table: every item, in time order. */
export function TimelineTable({ caption, lanes }: { caption: string; lanes: readonly Lane[] }) {
  const order = inTimeOrder(lanes);
  return (
    <div className="max-h-96 overflow-auto">
      <table className="w-full text-left text-xs">
        <caption className="sr-only">{caption}</caption>
        <thead className="sticky top-0 bg-card text-muted-foreground">
          <tr className="border-b">
            <th scope="col" className="py-2 pr-3 font-normal">
              From
            </th>
            <th scope="col" className="py-2 pr-3 font-normal">
              To
            </th>
            <th scope="col" className="py-2 pr-3 font-normal">
              Lane
            </th>
            <th scope="col" className="py-2 pr-3 font-normal">
              What
            </th>
          </tr>
        </thead>
        <tbody>
          {order.map(({ lane, item }) => (
            <tr key={item.id} className="border-b align-top last:border-0">
              <td className="py-1.5 pr-3 whitespace-nowrap tabular-nums">
                {precise(new Date(item.start))}
              </td>
              <td className="py-1.5 pr-3 whitespace-nowrap tabular-nums">
                {isMoment(item) ? "" : precise(new Date(item.end))}
              </td>
              <td className="py-1.5 pr-3 whitespace-nowrap">{lanes[lane]?.name}</td>
              <td className="py-1.5 pr-3">
                <span className="font-medium">{item.title}</span>
                {item.lines.length > 0 && (
                  <span className="text-muted-foreground">. {item.lines.join(". ")}</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

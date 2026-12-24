/**
 * A time chart drawn in SVG with d3's scales and line shapes (ADR 0064), to the dataviz
 * rules: 2px lines, a dot where a value has none beside it; hairline grid; a reference (a threshold) dashed, in the secondary ink,
 * under the data, named with its number at its end; end dots ringed in the surface colour;
 * names at the line ends only where they sit apart; a legend for two series or more; a
 * crosshair that snaps to the nearest bin, with one tooltip for every series, on hover and
 * from the keyboard. Every value is also in the chart's table (TimeTable).
 */
import { scaleLinear, scaleLog, scaleSymlog, scaleTime } from "d3-scale";
import { curveLinear, curveStepAfter, line } from "d3-shape";
import { useMemo, useState, type KeyboardEvent, type PointerEvent } from "react";
import { axisNumber, bin, tick as timeTick, value as written } from "./format";
import {
  apart,
  decades,
  last,
  lonely,
  nearest,
  powersOfTen,
  spaced,
  times,
  top,
  valueAt,
  type Point,
} from "./geometry";
import { LineKey } from "./line-key";
import { useWidth } from "./use-width";

export interface Series {
  id: string; // what it is (a service): its colour follows it
  name: string; // as the legend, the end label and the tooltip write it
  color: string;
  points: readonly Point[];
  curve?: "linear" | "step"; // step: a count that holds until the next point
}

/** A line to read the series against, such as a threshold. */
export interface Reference {
  name: string;
  points: readonly Point[];
}

export interface TimeChartProps {
  label: string; // what the chart shows, for screen readers
  series: readonly Series[];
  reference?: Reference | undefined;
  domain: readonly [number, number]; // the span asked for, so a quiet stretch shows as empty
  stepMs: number; // a bin's length
  height?: number; // the plot's; the axis band comes on top of it
  // "log" for values that span powers of ten, as anomaly scores do (a quiet minute near 1,
  // an outage past 1,000): symlog, so 0 stays 0, with a tick at each power of ten.
  // "ratio" for shares of a line (ADR 0067), 0.03 to 600: a true log scale, a tick at each
  // power of ten from the smallest share's; 0 is drawn at the bottom.
  scale?: "linear" | "log" | "ratio";
  format?: (value: number) => string; // the values' and the value axis's, if not the default
}

const MARGIN = { top: 12, bottom: 28, left: 48, right: 16 };
const LABELS = 112; // room right of the plot for the names and numbers at the line ends
const LABEL_GAP = 14; // labels nearer than this would overlap
const TOOLTIP = 208;

export function TimeChart({
  label,
  series,
  reference,
  domain,
  stepMs,
  height = 160,
  scale = "linear",
  format = written,
}: TimeChartProps) {
  const [box, width] = useWidth<HTMLDivElement>();
  const [at, setAt] = useState<number | null>(null); // the index, into `all`, under the crosshair
  const lists = useMemo(
    () => [...series.map((s) => s.points), ...(reference ? [reference.points] : [])],
    [series, reference],
  );
  const all = useMemo(() => times(lists), [lists]);

  const highest = top(lists);
  const logTicks = powersOfTen(highest);
  const ratioTicks = decades(lists);
  const y =
    scale === "log"
      ? scaleSymlog()
          .domain([0, logTicks.at(-1) ?? 1])
          .range([height, 0])
      : scale === "ratio"
        ? scaleLog()
            .domain([ratioTicks[0] ?? 0.1, ratioTicks.at(-1) ?? 1])
            .range([height, 0])
            .clamp(true)
        : scaleLinear().domain([0, highest]).nice(4).range([height, 0]);
  const yTicks = spaced(
    scale === "log" ? logTicks : scale === "ratio" ? ratioTicks : y.ticks(4),
    y,
    LABEL_GAP,
  );
  const yWritten = scale === "ratio" ? format : axisNumber(yTicks.at(-1) ?? 1);

  // The reference is always named at its end; the series only where every end sits apart.
  const referenceEnd = reference ? last(reference.points) : undefined;
  const referenceY = referenceEnd?.v != null ? y(referenceEnd.v) : undefined;
  const ends = series.flatMap((s) => {
    const end = last(s.points);
    return end?.v != null ? [{ series: s, value: end.v, y: y(end.v) }] : [];
  });
  const named = apart(
    [...ends.map((end) => end.y), ...(referenceY === undefined ? [] : [referenceY])],
    LABEL_GAP,
  )
    ? ends
    : [];
  const right = named.length > 0 || referenceY !== undefined ? LABELS : MARGIN.right;
  const plotWidth = Math.max(0, width - MARGIN.left - right);

  const x = scaleTime()
    .domain([new Date(domain[0]), new Date(domain[1])])
    .range([0, plotWidth]);
  const xTicks = x.ticks(Math.max(2, Math.floor(plotWidth / 110)));

  const pathOf = (s: Series) =>
    line<Point>()
      .defined((p) => p.v !== null)
      .x((p) => x(new Date(p.t)))
      .y((p) => y(p.v ?? 0))
      .curve(s.curve === "step" ? curveStepAfter : curveLinear)(s.points);
  // A threshold holds until it changes, and runs the plot's full width.
  const referencePath =
    reference === undefined
      ? null
      : line<Point>()
          .defined((p) => p.v !== null)
          .x((p) => x(new Date(p.t)))
          .y((p) => y(p.v ?? 0))
          .curve(curveStepAfter)(stretch(reference.points, domain));

  const t = at === null ? undefined : all[at];
  const crosshair = t === undefined ? undefined : x(new Date(t));

  function point(event: PointerEvent<SVGRectElement>) {
    const bounds = event.currentTarget.getBoundingClientRect();
    setAt(nearest(all, x.invert(event.clientX - bounds.left).getTime()));
  }

  function key(event: KeyboardEvent<HTMLDivElement>) {
    if (all.length === 0) return;
    const newest = all.length - 1;
    const moves: Record<string, (i: number) => number> = {
      ArrowLeft: (i) => Math.max(0, i - 1),
      ArrowRight: (i) => Math.min(newest, i + 1),
      Home: () => 0,
      End: () => newest,
    };
    const move = moves[event.key];
    if (move !== undefined) {
      event.preventDefault();
      setAt((i) => move(i ?? newest));
    } else if (event.key === "Escape") {
      setAt(null);
    }
  }

  return (
    <div className="flex flex-col gap-2">
      {series.length > 1 && (
        <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
          {series.map((s) => (
            <li key={s.id} className="flex items-center gap-1.5">
              <LineKey color={s.color} />
              {s.name}
            </li>
          ))}
        </ul>
      )}
      <div
        ref={box}
        className="relative rounded-md outline-none focus-visible:ring-2 focus-visible:ring-ring"
        style={{ height: height + MARGIN.top + MARGIN.bottom }}
        tabIndex={0}
        role="group"
        aria-label={`${label}. Arrow keys move through the times; the table has every value.`}
        onKeyDown={key}
        onFocus={() => setAt((i) => i ?? (all.length > 0 ? all.length - 1 : null))}
        onBlur={() => setAt(null)}
      >
        {width > 0 && (
          <svg width={width} height={height + MARGIN.top + MARGIN.bottom} aria-hidden>
            <g transform={`translate(${MARGIN.left},${MARGIN.top})`}>
              {yTicks.map((tick, i) => (
                <g key={tick}>
                  <line
                    x1={0}
                    x2={plotWidth}
                    y1={y(tick)}
                    y2={y(tick)}
                    stroke={i === 0 ? "var(--chart-axis)" : "var(--chart-grid)"}
                  />
                  <text
                    x={-8}
                    y={y(tick)}
                    dy="0.32em"
                    textAnchor="end"
                    className="fill-muted-foreground text-[11px] tabular-nums"
                  >
                    {yWritten(tick)}
                  </text>
                </g>
              ))}
              {xTicks.map((tick) => (
                <text
                  key={tick.getTime()}
                  x={x(tick)}
                  y={height + 18}
                  textAnchor="middle"
                  className="fill-muted-foreground text-[11px] tabular-nums"
                >
                  {timeTick(tick)}
                </text>
              ))}
              {referencePath !== null && (
                <path
                  d={referencePath}
                  fill="none"
                  stroke="var(--chart-reference)"
                  strokeWidth={1.5}
                  strokeDasharray="6 4"
                />
              )}
              {series.map((s) => (
                <path
                  key={s.id}
                  d={pathOf(s) ?? ""}
                  fill="none"
                  stroke={s.color}
                  strokeWidth={2}
                  strokeLinejoin="round"
                  strokeLinecap="round"
                />
              ))}
              {series.flatMap((s) =>
                lonely(s.points).map((p) => (
                  <circle
                    key={`${s.id}-${p.t}`}
                    cx={x(new Date(p.t))}
                    cy={y(p.v ?? 0)}
                    r={3}
                    fill={s.color}
                  />
                )),
              )}
              {ends.map((end) => {
                const at = last(end.series.points);
                return at === undefined ? null : (
                  <circle
                    key={end.series.id}
                    cx={x(new Date(at.t))}
                    cy={end.y}
                    r={4}
                    fill={end.series.color}
                    stroke="var(--card)"
                    strokeWidth={2}
                  />
                );
              })}
              {named.map((end) => (
                <text
                  key={end.series.id}
                  x={plotWidth + 10}
                  y={end.y}
                  dy="0.32em"
                  className="fill-foreground text-[11px] tabular-nums"
                >
                  {series.length > 1
                    ? `${end.series.name} ${format(end.value)}`
                    : format(end.value)}
                </text>
              ))}
              {reference !== undefined && referenceY !== undefined && referenceEnd?.v != null && (
                <text
                  x={plotWidth + 10}
                  y={referenceY}
                  dy="0.32em"
                  className="fill-muted-foreground text-[11px] tabular-nums"
                >
                  {`${reference.name} ${format(referenceEnd.v)}`}
                </text>
              )}
              {crosshair !== undefined && t !== undefined && (
                <g>
                  <line
                    x1={crosshair}
                    x2={crosshair}
                    y1={0}
                    y2={height}
                    stroke="var(--chart-axis)"
                  />
                  {series.map((s) => {
                    const v = valueAt(s.points, t);
                    return v === null ? null : (
                      <circle
                        key={s.id}
                        cx={crosshair}
                        cy={y(v)}
                        r={4}
                        fill={s.color}
                        stroke="var(--card)"
                        strokeWidth={2}
                      />
                    );
                  })}
                </g>
              )}
              <rect
                width={plotWidth}
                height={height}
                fill="transparent"
                onPointerMove={point}
                onPointerLeave={() => setAt(null)}
              />
            </g>
          </svg>
        )}
        {crosshair !== undefined && t !== undefined && (
          <div
            role="status"
            className="pointer-events-none absolute z-10 rounded-md border bg-popover px-3 py-2 text-xs text-popover-foreground shadow-md"
            style={{
              width: TOOLTIP,
              top: MARGIN.top,
              // Beside the crosshair, on the side with room; on a phone, neither has it.
              left:
                MARGIN.left + crosshair + 12 + TOOLTIP > width
                  ? Math.max(0, MARGIN.left + crosshair - 12 - TOOLTIP)
                  : MARGIN.left + crosshair + 12,
            }}
          >
            <p className="mb-1 text-muted-foreground">{bin(t, stepMs)}</p>
            <ul className="flex flex-col gap-1">
              {series.map((s) => {
                const v = valueAt(s.points, t);
                return (
                  <li key={s.id} className="flex items-center gap-2">
                    <LineKey color={s.color} />
                    <span className="font-semibold tabular-nums">
                      {v === null ? "no data" : format(v)}
                    </span>
                    <span className="text-muted-foreground">{s.name}</span>
                  </li>
                );
              })}
              {reference !== undefined && (
                <li className="flex items-center gap-2">
                  <LineKey color="var(--chart-reference)" dashed />
                  <span className="font-semibold tabular-nums">
                    {format(valueAt(reference.points, t) ?? referenceEnd?.v ?? 0)}
                  </span>
                  <span className="text-muted-foreground">{reference.name}</span>
                </li>
              )}
            </ul>
          </div>
        )}
      </div>
    </div>
  );
}

/** A reference's points, its first value from the domain's start and its last to its end. */
function stretch(points: readonly Point[], domain: readonly [number, number]): Point[] {
  const values = points.filter((p) => p.v !== null);
  const first = values[0];
  const final = values.at(-1);
  if (first === undefined || final === undefined) return [];
  return [{ t: domain[0], v: first.v }, ...values, { t: domain[1], v: final.v }];
}

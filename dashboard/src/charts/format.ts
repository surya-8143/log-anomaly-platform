/**
 * How the charts write numbers and times: numbers in full under 10,000 and compact past
 * it, in English as the rest of the page is; times in the reader's own way.
 */

const FULL = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const COMPACT = new Intl.NumberFormat("en-US", {
  notation: "compact",
  maximumFractionDigits: 1,
});
const CLOCK = new Intl.DateTimeFormat(undefined, {
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
const DAY = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });

/** A tick's label on a value axis whose top is `top`: one style for the whole axis. */
export function axisNumber(top: number): (value: number) => string {
  return top >= 10_000 ? (value) => COMPACT.format(value) : (value) => FULL.format(value);
}

/** A value as the tooltip, an end label or the table writes it. */
export function value(value: number): string {
  return Math.abs(value) >= 10_000 ? COMPACT.format(value) : FULL.format(value);
}

const MOMENT = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
const SECONDS = new Intl.DateTimeFormat(undefined, {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

/** A moment as the page's text writes it: the date and the time, in 24 hours as the axes. */
export function moment(date: Date): string {
  return MOMENT.format(date);
}

/** The time of day to the second, in 24 hours. */
export function clock(date: Date): string {
  return SECONDS.format(date);
}

const MILLIS = new Intl.DateTimeFormat(undefined, {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  fractionalSecondDigits: 3,
  hourCycle: "h23",
});
const MS = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });
const S = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });

/** A log line's time of day, to the millisecond. */
export function precise(date: Date): string {
  return MILLIS.format(date);
}

/** A short time: "0 ms", "12.5 ms", "1.25 s". */
export function span(ms: number): string {
  return ms < 1_000 ? `${MS.format(ms)} ms` : `${S.format(ms / 1_000)} s`;
}

/** How long after a trace's first line: "+0 ms", "+12.5 ms", "+1.25 s". */
export function offset(ms: number): string {
  return `+${span(ms)}`;
}

/** A time axis's tick: the date at midnight, else the time of day, in 24 hours. */
export function tick(date: Date): string {
  return date.getHours() === 0 && date.getMinutes() === 0 ? DAY.format(date) : CLOCK.format(date);
}

/** A bin's time: its start, or its start and end when it is longer than a minute. */
export function bin(startMs: number, stepMs: number): string {
  const start = new Date(startMs);
  const day = DAY.format(start);
  if (stepMs <= 60_000) return `${day}, ${CLOCK.format(start)}`;
  return `${day}, ${CLOCK.format(start)}–${CLOCK.format(new Date(startMs + stepMs))}`;
}

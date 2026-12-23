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

const SHARE = new Intl.NumberFormat("en-US", { maximumSignificantDigits: 2 });

/** A share of a line (score ÷ threshold): "0.25×", "1.5×", "660×"; two figures are enough. */
export function share(value: number): string {
  return `${SHARE.format(value)}×`;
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

/**
 * A length of time, as the page writes how long something lasted or took: "0.4 s",
 * "47.3 s", "4 min 30 s", "1 h 5 min", "2 d 3 h". A negative one has a minus sign.
 */
export function duration(ms: number): string {
  if (ms < 0) return `−${duration(-ms)}`;
  const tenths = Math.round(ms / 100);
  if (tenths < 600) return `${S.format(tenths / 10)} s`;
  const seconds = Math.round(ms / 1_000);
  const [big, small, bigUnit, smallUnit] =
    seconds < 3_600
      ? [Math.floor(seconds / 60), seconds % 60, "min", "s"]
      : seconds < 86_400
        ? [Math.floor(seconds / 3_600), Math.floor((seconds % 3_600) / 60), "h", "min"]
        : [Math.floor(seconds / 86_400), Math.floor((seconds % 86_400) / 3_600), "d", "h"];
  return small === 0 ? `${big} ${bigUnit}` : `${big} ${bigUnit} ${small} ${smallUnit}`;
}

/** Whether a time axis's ticks are under a minute apart: then it writes them to the second. */
export function underAMinute(ticks: readonly Date[]): boolean {
  return ticks.some((t, i) => i > 0 && t.getTime() - (ticks[i - 1]?.getTime() ?? 0) < 60_000);
}

/** How a time axis writes its ticks: to the second when they are under a minute apart. */
export function ticksWritten(ticks: readonly Date[]): (date: Date) => string {
  return underAMinute(ticks) ? clock : tick;
}

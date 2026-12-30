/**
 * The recording's clock (ADR 0111). The page is told that it is the moment that is played, so
 * the times it shows are the real ones of that day and it needs no other code. The clock runs
 * as fast as a real one, jumps when asked, and stands still at the recording's end.
 */
export class Player {
  readonly start: number;
  readonly end: number;
  readonly #ticks: () => number;
  #from: number; // the moment played when `#since` was read
  #since: number;
  readonly #listeners = new Set<() => void>();

  /** `ticks` counts real milliseconds; it is not Date.now, which this clock replaces. */
  constructor(
    { start, end }: { start: string; end: string },
    ticks: () => number = () => performance.now(),
  ) {
    this.start = Date.parse(start);
    this.end = Date.parse(end);
    this.#ticks = ticks;
    this.#from = this.start;
    this.#since = ticks();
  }

  /** The moment that is played, as Date.now gives one. */
  readonly now = (): number =>
    Math.floor(Math.min(this.end, this.#from + this.#ticks() - this.#since));

  /** Goes on from this moment, or from the recording's nearest one. */
  jump(to: number): void {
    this.#from = Math.min(this.end, Math.max(this.start, to));
    this.#since = this.#ticks();
    for (const listener of this.#listeners) listener();
  }

  /** Calls `listener` after each jump; returns how to stop. */
  readonly subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener);
    return () => {
      this.#listeners.delete(listener);
    };
  };
}

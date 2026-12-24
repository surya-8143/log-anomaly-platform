import { afterAll, beforeAll } from "vitest";

/**
 * Gives every element a chart measures `px` of width, for this file's tests: a chart draws
 * nothing until it has one (`useWidth`), and jsdom lays nothing out, so there it never has.
 */
export function drawnAt(px: number): void {
  const kept = globalThis.ResizeObserver;
  class Measured {
    private readonly tell: ResizeObserverCallback;
    constructor(tell: ResizeObserverCallback) {
      this.tell = tell;
    }
    observe(target: Element): void {
      const entry = { target, contentRect: { width: px, height: 0 } };
      this.tell([entry as unknown as ResizeObserverEntry], this as unknown as ResizeObserver);
    }
    unobserve(): void {}
    disconnect(): void {}
  }
  beforeAll(() => {
    globalThis.ResizeObserver = Measured;
  });
  afterAll(() => {
    globalThis.ResizeObserver = kept;
  });
}

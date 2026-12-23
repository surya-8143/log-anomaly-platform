import { describe, expect, it } from "vitest";
import { stateOf, type Asked } from "./states-data";

function asked(fields: Partial<Asked<string>>): Asked<string> {
  return {
    data: undefined,
    error: null,
    dataUpdatedAt: 0,
    isFetching: false,
    isPlaceholderData: false,
    refetch: () => undefined,
    ...fields,
  };
}

describe("what a part shows of its query", () => {
  it("waits for a first answer", () => {
    expect(stateOf(asked({ isFetching: true }))).toBe("waiting");
  });

  it("shows an answer, and one borrowed while its own is asked", () => {
    expect(stateOf(asked({ data: "x" }))).toBe("answered");
    expect(stateOf(asked({ data: "x", isPlaceholderData: true, isFetching: true }))).toBe(
      "answered",
    );
  });

  it("is refused with nothing to show", () => {
    expect(stateOf(asked({ error: new Error("no") }))).toBe("refused");
  });

  it("keeps an earlier answer when asking again failed", () => {
    expect(stateOf(asked({ data: "x", error: new Error("no") }))).toBe("stale");
  });

  it("is refused when the data was borrowed from another question", () => {
    expect(stateOf(asked({ data: "x", error: new Error("no"), isPlaceholderData: true }))).toBe(
      "refused",
    );
  });
});

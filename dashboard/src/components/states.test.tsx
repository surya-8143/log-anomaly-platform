import { screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/client";
import { problem } from "@/test/data";
import { renderWith } from "@/test/render";
import { Answer } from "./states";
import type { Asked } from "./states-data";

function asked(fields: Partial<Asked<string>>): Asked<string> {
  return {
    data: undefined,
    error: null,
    dataUpdatedAt: Date.parse("2026-12-22T04:00:54Z"), // 09:30:54 on the tests' clock
    isFetching: false,
    isPlaceholderData: false,
    refetch: vi.fn(),
    ...fields,
  };
}

function show(query: Asked<string>, words?: (error: Error) => string | undefined) {
  return renderWith(
    <Answer query={query} waiting="Reading the things…" words={words}>
      {(data) => <p>The answer: {data}</p>}
    </Answer>,
  );
}

const down = new ApiError(503, problem(503, "MLflow is not answering."));
const missing = new ApiError(404, problem(404, "No such thing."));

describe("a query's part of the page", () => {
  it("waits for a first answer, then shows it", () => {
    const { rerender, wrap } = show(asked({ isFetching: true }));
    expect(screen.getByRole("status")).toHaveTextContent("Reading the things…");
    rerender(
      wrap(
        <Answer query={asked({ data: "42" })} waiting="Reading the things…">
          {(data) => <p>The answer: {data}</p>}
        </Answer>,
      ),
    );
    expect(screen.getByText("The answer: 42")).toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("says what was refused, in a page's own words when it knows the error, and asks again", async () => {
    const query = asked({ error: down });
    const { user } = show(query, (error) =>
      error instanceof ApiError && error.status === 503 ? "MLflow cannot be reached." : undefined,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("MLflow cannot be reached.");
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(query.refetch).toHaveBeenCalledOnce();
  });

  it("offers no Try again for a request that would be refused again", () => {
    show(asked({ error: missing }));
    expect(screen.getByRole("alert")).toHaveTextContent("No such thing.");
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  });

  it("keeps an earlier answer when asking again failed, dated, with Try again", async () => {
    const query = asked({ data: "42", error: new TypeError("Failed to fetch") });
    const { user } = show(query);
    expect(screen.getByText("The answer: 42")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Shown as the API answered at 09:30:54: asking again failed. The API cannot be reached.",
    );
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(query.refetch).toHaveBeenCalledOnce();
  });

  it("says asking again while it asks, still a button the keyboard keeps", () => {
    show(asked({ error: down, isFetching: true }));
    const again = screen.getByRole("button", { name: "Asking again…" });
    expect(again).toBeEnabled();
  });

  it("is refused, not stale, when its data was borrowed from another question", () => {
    show(asked({ data: "the old span", error: down, isPlaceholderData: true }));
    expect(screen.getByRole("alert")).toHaveTextContent("MLflow is not answering.");
    expect(screen.queryByText(/the old span/)).not.toBeInTheDocument();
  });
});

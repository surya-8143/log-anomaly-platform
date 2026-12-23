import { act, screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw/http";
import { describe, expect, it } from "vitest";
import { health, problem, serviceNow, type Schemas } from "@/test/data";
import { renderAt } from "@/test/render";
import { at, server } from "@/test/server";

/** The Overview's three routes; `scores` and `health` answer in turn, the last again. */
function overview({
  healths = [() => HttpResponse.json(health())],
  scores = [ok],
}: {
  healths?: (() => Response)[];
  scores?: ((since: string, until: string) => Response)[];
} = {}) {
  let h = 0;
  let s = 0;
  server.use(
    http.get(at("/api/health"), () => healths[Math.min(h++, healths.length - 1)]!()),
    http.get(at("/api/incidents"), () => HttpResponse.json({ items: [], next: null })),
    http.get(at("/api/scores"), ({ request }) => {
      const query = new URL(request.url).searchParams;
      return scores[Math.min(s++, scores.length - 1)]!(query.get("since")!, query.get("until")!);
    }),
  );
}

function ok(since: string, until: string): Response {
  const items: Schemas["ScoreBin"][] = ["shop-storefront", "shop-orders"].map((service) => ({
    start_at: since,
    service,
    score: 0.5,
    threshold: 4,
    alert: false,
    lines: 300,
    errors: 0,
  }));
  return HttpResponse.json({ since, until, step_s: 60, items } satisfies Schemas["Scores"]);
}

describe("the Overview", () => {
  it("shows the newest minute's tiles", async () => {
    overview({
      healths: [
        () =>
          HttpResponse.json(
            health({
              services: [
                serviceNow("shop-storefront", { alert: true, lines: 500, errors: 7 }),
                serviceNow("shop-orders"),
                serviceNow("shop-payments"),
              ],
            }),
          ),
      ],
    });
    await renderAt("/");
    expect(await screen.findByText("1 of 3")).toBeInTheDocument();
    const alerting = screen.getByText("Services alerting").closest("li")!;
    expect(within(alerting).getByText("storefront")).toBeInTheDocument(); // the one alerting
    expect(screen.getByText("1,100")).toBeInTheDocument(); // lines in the newest minute
    expect(screen.getByText("7 at level error")).toBeInTheDocument();
    expect(screen.getByText("None open")).toBeInTheDocument();
    expect(screen.getByText("09:30:54")).toBeInTheDocument(); // the newest line, on the reader's clock
    expect(await screen.findByRole("heading", { name: "Anomaly score" })).toBeInTheDocument();
  });

  it("keeps its heading, and says why, when the API refuses", async () => {
    overview({
      healths: [
        () => HttpResponse.json(problem(503, "platform-db is not answering."), { status: 503 }),
      ],
    });
    await renderAt("/");
    expect(await screen.findByRole("alert")).toHaveTextContent("platform-db is not answering.");
    expect(screen.getByRole("heading", { name: "Overview", level: 1 })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("keeps the tiles when a refresh fails, with a note and Try again", async () => {
    overview({ healths: [() => HttpResponse.json(health()), () => HttpResponse.error()] });
    const { queries } = await renderAt("/");
    await screen.findByText("0 of 3");
    await act(() => queries.refetchQueries({ queryKey: ["health"] }));
    expect(
      await screen.findByText(/Shown as the API answered at .*: asking again failed\./),
    ).toBeInTheDocument();
    expect(screen.getByText("0 of 3")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Try again" })).not.toHaveLength(0);
  });

  it("says a new span was refused, instead of showing the old span's charts", async () => {
    overview({
      scores: [
        ok,
        () => HttpResponse.json(problem(503, "Scores cannot be read now."), { status: 503 }),
      ],
    });
    const { user } = await renderAt("/");
    expect(await screen.findByRole("heading", { name: "Anomaly score" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "6 hours" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Scores cannot be read now.");
    expect(screen.queryByRole("heading", { name: "Anomaly score" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "6 hours" })).toHaveAttribute("aria-pressed", "true");
  });
});

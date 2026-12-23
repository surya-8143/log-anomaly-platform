import { screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw/http";
import { describe, expect, it } from "vitest";
import { at as time, problem, type Schemas } from "@/test/data";
import { liveFeed } from "@/test/live";
import { renderAt } from "@/test/render";
import { at, server } from "@/test/server";

const SCENARIO: Schemas["Scenario"] = {
  name: "payments_crash",
  target: "shop-payments",
  description: "Stops the payments service.",
  duration_s: 60,
  params: {},
};

function fault(id: number, fields: Partial<Schemas["Fault"]> = {}): Schemas["Fault"] {
  return {
    id,
    scenario: "payments_crash",
    target: "shop-payments",
    params: {},
    duration_s: 60,
    requested_at: time(0),
    started_at: time(0.5),
    planned_end: time(1.5),
    ended_at: time(1.5),
    status: "ended",
    error: null,
    campaign_id: null,
    started_by: "viewer",
    ...fields,
  };
}

function detail(id: number, fields: Partial<Schemas["FaultDetail"]> = {}): Schemas["FaultDetail"] {
  return {
    ...fault(id),
    until: time(3.5),
    incidents: [],
    first_detected_at: null,
    first_joined_at: null,
    time_to_detect_s: null,
    judged_until: time(10),
    judged_minutes: 6,
    verdict: "missed",
    checked_at: time(11),
    ...fields,
  };
}

/** The Chaos Lab's routes; `scenarios` answer in turn, the last again. */
function lab({
  scenarios = [
    () => HttpResponse.json({ items: [SCENARIO], next_start_at: null, demo_every_s: 600 }),
  ],
  details = {},
}: {
  scenarios?: (() => Response)[];
  details?: Record<string, () => Response>;
} = {}) {
  let s = 0;
  const started: unknown[] = [];
  server.use(
    http.get(at("/api/chaos/faults"), () => HttpResponse.json({ items: [fault(20)], next: null })),
    http.get(at("/api/chaos/scenarios"), () => scenarios[Math.min(s++, scenarios.length - 1)]!()),
    http.get(at("/api/chaos/faults/:id"), ({ params }) =>
      (details[String(params["id"])] ?? (() => HttpResponse.json(detail(Number(params["id"])))))(),
    ),
    http.get(at("/api/anomalies"), () => HttpResponse.json({ items: [], next: null })),
    http.post(at("/api/chaos/faults"), async ({ request }) => {
      started.push(await request.json());
      return HttpResponse.json(
        fault(21, { status: "starting", started_at: null, ended_at: null }),
        {
          status: 201,
        },
      );
    }),
  );
  liveFeed();
  return started;
}

describe("the Chaos Lab", () => {
  it("lists the scenarios and the recent faults, each to watch", async () => {
    lab();
    await renderAt("/chaos");
    expect(await screen.findByRole("button", { name: "Start Payments crash" })).toBeEnabled();
    const recent = await screen.findByRole("table");
    const row = within(recent).getAllByRole("row")[1]!;
    expect(within(row).getByText("20")).toBeInTheDocument();
    expect(within(row).getByRole("link", { name: "Watch" })).toHaveAttribute(
      "href",
      "/chaos?fault=20",
    );
  });

  it("starts a fault, and watches it from the address", async () => {
    const started = lab();
    const { router, user } = await renderAt("/chaos");
    await user.click(await screen.findByRole("button", { name: "Start Payments crash" }));
    expect(await screen.findByRole("heading", { name: /^Fault 21/ })).toBeInTheDocument();
    expect(router.state.location.search).toBe("?fault=21");
    expect(started).toEqual([{ scenario: "payments_crash" }]);
  });

  it("says when chaos-controller is down, and asks again on Try again", async () => {
    lab({
      scenarios: [
        () =>
          HttpResponse.json(problem(503, "chaos-controller is not answering."), { status: 503 }),
        () => HttpResponse.json({ items: [SCENARIO], next_start_at: null, demo_every_s: 600 }),
      ],
    });
    const { user } = await renderAt("/chaos");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "chaos-controller cannot be reached: no fault can be started now.",
    );
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("button", { name: "Start Payments crash" })).toBeInTheDocument();
  });

  it("says that no fault has an unknown ID, with no Try again", async () => {
    lab({
      details: { "999": () => HttpResponse.json(problem(404, "No such fault."), { status: 404 }) },
    });
    await renderAt("/chaos?fault=999");
    expect(await screen.findByText("No fault has the ID 999.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Fault 999" })).toBeInTheDocument();
    const watched = screen.getByRole("region", { name: "Fault 999" });
    expect(within(watched).queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  });

  it("gives a detected fault's time to detect and the incident that took its sign", async () => {
    const took: Schemas["TookIt"] = {
      incident_id: "d130c0cd".padEnd(32, "0"),
      status: "resolved",
      severity: "critical",
      signals: 4,
      first_detected_at: time(1.1),
      first_joined_at: time(1.3),
    };
    lab({
      details: {
        "20": () =>
          HttpResponse.json(
            detail(20, {
              verdict: "detected",
              time_to_detect_s: 48.2,
              first_detected_at: took.first_detected_at,
              first_joined_at: took.first_joined_at,
              incidents: [took],
            }),
          ),
      },
    });
    await renderAt("/chaos?fault=20");
    expect(await screen.findByText("Detected")).toBeInTheDocument();
    expect(screen.getByText("48 s")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "d130c0cd" })).toHaveAttribute(
      "href",
      `/incidents/${took.incident_id}`,
    );
  });
});

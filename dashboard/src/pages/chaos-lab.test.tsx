import { screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw/http";
import type { Anomaly } from "contracts";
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

/** The Chaos Lab's routes; `scenarios` answer in turn, the last again. Returns its feed too. */
function lab({
  faults = [fault(20)],
  scenarios = [
    () => HttpResponse.json({ items: [SCENARIO], next_start_at: null, demo_every_s: 600 }),
  ],
  details = {},
}: {
  faults?: Schemas["Fault"][];
  scenarios?: (() => Response)[];
  details?: Record<string, () => Response>;
} = {}) {
  let s = 0;
  const started: unknown[] = [];
  const asked = { fault: 0, anomalies: 0 };
  server.use(
    http.get(at("/api/chaos/faults"), () => HttpResponse.json({ items: faults, next: null })),
    http.get(at("/api/chaos/scenarios"), () => scenarios[Math.min(s++, scenarios.length - 1)]!()),
    http.get(at("/api/chaos/faults/:id"), ({ params }) => {
      asked.fault += 1;
      const id = String(params["id"]);
      return (details[id] ?? (() => HttpResponse.json(detail(Number(id)))))();
    }),
    http.get(at("/api/anomalies"), () => {
      asked.anomalies += 1;
      return HttpResponse.json({ items: [], next: null });
    }),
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
  return { ...liveFeed(), started, asked };
}

/** What the detail of a fault that is still in place says. */
const IN_PLACE = {
  status: "running",
  ended_at: null,
  until: null,
  verdict: "watching",
  judged_until: null,
  judged_minutes: 0,
} satisfies Partial<Schemas["FaultDetail"]>;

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
    const { started } = lab();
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

  it("says why a start was refused, in the API's words", async () => {
    lab();
    server.use(
      http.post(at("/api/chaos/faults"), () =>
        HttpResponse.json(problem(429, "The demo's next fault may start in 4 min."), {
          status: 429,
        }),
      ),
    );
    const { router, user } = await renderAt("/chaos");
    await user.click(await screen.findByRole("button", { name: "Start Payments crash" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("may start in 4 min.");
    expect(router.state.location.search).toBe("");
  });

  it("starts none while one is in place, which it offers to watch", async () => {
    lab({ faults: [fault(20, { status: "running", ended_at: null })] });
    await renderAt("/chaos");
    expect(await screen.findByRole("link", { name: "Watch it" })).toHaveAttribute(
      "href",
      "/chaos?fault=20",
    );
    expect(await screen.findByRole("button", { name: "Start Payments crash" })).toBeDisabled();
    expect(screen.getByText(/chaos-controller runs one fault at a time\.$/)).toBeInTheDocument();
  });

  it("starts none until the demo's wait is over", async () => {
    const next_start_at = new Date(Date.now() + 5 * 60_000).toISOString();
    lab({
      faults: [],
      scenarios: [() => HttpResponse.json({ items: [SCENARIO], next_start_at, demo_every_s: 600 })],
    });
    await renderAt("/chaos");
    expect(await screen.findByText("No fault yet: start one above.")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Start Payments crash" })).toBeDisabled();
    expect(
      screen.getByText(/^The demo starts one fault every 10 min: the next one in (5|4) min/),
    ).toBeInTheDocument();
  });

  it("lets the admin heal the fault it watches, and says why when that was refused", async () => {
    let healed = false;
    lab({
      details: { "20": () => HttpResponse.json(detail(20, healed ? {} : IN_PLACE)) },
    });
    const stops = [
      () => HttpResponse.json(problem(503, "chaos-controller is not answering."), { status: 503 }),
      () => {
        healed = true;
        return HttpResponse.json(fault(20, { status: "stopped" }));
      },
    ];
    server.use(http.post(at("/api/chaos/faults/20/stop"), () => stops.shift()!()));
    const { user } = await renderAt("/chaos?fault=20", {
      user: { username: "admin", role: "admin" },
    });
    await user.click(await screen.findByRole("button", { name: "Heal it now" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("chaos-controller is not answering");
    await user.click(screen.getByRole("button", { name: "Heal it now" }));
    expect(await screen.findByText("Missed")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Heal it now" })).not.toBeInTheDocument();
  });

  it("offers a viewer no way to heal it", async () => {
    lab({ details: { "20": () => HttpResponse.json(detail(20, IN_PLACE)) } });
    const { router, user } = await renderAt("/chaos?fault=20");
    expect(await screen.findByText("Watching", { selector: "span" })).toBeInTheDocument();
    expect(screen.getByText("since the injection")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Heal it now" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Stop watching" }));
    expect(router.state.location.search).toBe("");
    expect(screen.queryByRole("heading", { name: /^Fault 20/ })).not.toBeInTheDocument();
  });

  it("moves with the live feed: a sign as it comes, and the fault read again at each step", async () => {
    const { send, asked } = lab({
      details: { "20": () => HttpResponse.json(detail(20, IN_PLACE)) },
    });
    const { user } = await renderAt("/chaos?fault=20");
    expect(await screen.findByText("Live")).toBeInTheDocument();
    const figure = await screen.findByRole("figure");
    await user.click(within(figure).getByRole("button", { name: "Table" }));
    expect(within(figure).queryByText(/an unusual minute/)).not.toBeInTheDocument();

    send({
      type: "anomaly",
      data: {
        anomaly_id: "a1",
        kind: "window",
        detected_at: time(2.1),
        start: time(1),
        end: time(2),
        services: ["shop-payments"],
        trace_id: null,
        score: 9,
        threshold: 2,
        lines: 0,
        errors: 0,
        keys: null,
        unseen: [],
        model: "shop_windows",
        model_version: 1,
      } satisfies Anomaly,
    });
    expect(await within(figure).findByText("payments: an unusual minute")).toBeInTheDocument();

    const before = { ...asked };
    send({ type: "judged", data: { judged_until: time(2) } });
    await expect.poll(() => asked.fault).toBe(before.fault + 1);
    expect(screen.getByText(/has judged the lines up to 09:32:00\.$/)).toBeInTheDocument();
    send({ type: "missed", count: 3 });
    await expect.poll(() => asked.anomalies).toBe(before.anomalies + 1);
    expect(asked.fault).toBe(before.fault + 2);
  });
});

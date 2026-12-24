import { screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw/http";
import { describe, expect, it } from "vitest";
import { at as time, incident, logLine, problem, type Schemas } from "@/test/data";
import { renderAt } from "@/test/render";
import { at, server } from "@/test/server";
import { MAX_ANOMALIES } from "./incidents-data";

type Detail = Schemas["IncidentDetail"];

const TRACE = "4bf92f3577b34da6a3ce929d0e0e4736";
const LISTED = incident(1); // opened at 09:21 on the tests' clock, resolved at 09:26

function anomaly(
  n: number,
  fields: Partial<Schemas["IncidentAnomaly"]> = {},
): Schemas["IncidentAnomaly"] {
  return {
    anomaly_id: `a${n}`,
    kind: "window",
    start_at: time(-10),
    end_at: time(-9),
    services: ["shop-orders"],
    trace_id: null,
    score: 12.5,
    threshold: 2,
    lines: 40,
    errors: 9,
    detected_at: time(-9),
    joined_at: time(-9),
    ...fields,
  };
}

function fault(fields: Partial<Schemas["FaultMatch"]> = {}): Schemas["FaultMatch"] {
  return {
    id: 7,
    scenario: "db_outage",
    target: "orders-db",
    params: {},
    duration_s: 60,
    requested_at: time(-11),
    started_at: time(-11),
    planned_end: time(-10),
    ended_at: time(-10),
    status: "ended",
    error: null,
    campaign_id: null,
    started_by: "viewer",
    until: time(-8),
    signals: 2,
    first_joined_at: time(-9),
    ...fields,
  };
}

/** An incident with nothing but its first anomaly: what a detail may lack, it lacks. */
function bare(fields: Partial<Detail> = {}): Detail {
  return {
    ...LISTED,
    services: ["shop-orders"],
    unseen: [],
    sample_traces: [],
    timeline: [{ kind: "opened", severity: "minor", at: time(-9), notification: null }],
    anomalies: [anomaly(1)],
    templates: [],
    sample_logs: [],
    error_logs: [],
    faults: [],
    ...fields,
  };
}

/** The incident's page, once the API answered `detail`. */
async function opened(detail: Detail) {
  server.use(
    http.get(at("/api/incidents/:incidentId"), ({ params }) => {
      expect(params["incidentId"]).toBe(detail.incident_id);
      return HttpResponse.json(detail);
    }),
  );
  const view = await renderAt(`/incidents/${detail.incident_id}`);
  await screen.findByText("Unusual for");
  return view;
}

/** A fact's value, by its term. */
function fact(term: string): string | null {
  return screen.getByText(term, { selector: "dt" }).nextElementSibling!.textContent;
}

/** A part of the page, by its title. */
function part(name: string) {
  return within(screen.getByRole("heading", { name }).closest("section")!);
}

/** A table's rows, each its cells' words. */
function rows(table: HTMLElement): (string | null)[][] {
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) =>
      within(row)
        .getAllByRole("cell")
        .map((cell) => cell.textContent),
    );
}

describe("an incident's page", () => {
  it("names the ID while it reads, and says no incident has it when the API knows none", async () => {
    const id = "6f1c2a52-0d3e-4b7a-9c1f-2e8d4a6b7c90";
    let answer: (response: Response) => void = () => {};
    server.use(
      http.get(at("/api/incidents/:incidentId"), () => new Promise<Response>((r) => (answer = r))),
    );
    await renderAt(`/incidents/${id}`);
    expect(await screen.findByRole("status")).toHaveTextContent("Reading the incident…");
    expect(screen.getByText(id)).toBeInTheDocument();
    answer(HttpResponse.json(problem(404, "Incident not found."), { status: 404 }));
    expect(await screen.findByRole("alert")).toHaveTextContent(`No incident has the ID ${id}.`);
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  });

  it("says in the API's words any other refusal, with Try again", async () => {
    server.use(
      http.get(at("/api/incidents/:incidentId"), () =>
        HttpResponse.json(problem(503, "platform-db is not answering."), { status: 503 }),
      ),
    );
    await renderAt(`/incidents/${LISTED.incident_id}`);
    expect(await screen.findByRole("alert")).toHaveTextContent("platform-db is not answering.");
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("says what it is, when, and what happened to it", async () => {
    await opened(
      bare({
        severity: "critical",
        timeline: [
          { kind: "opened", severity: "minor", at: time(-9), notification: "sent" },
          { kind: "escalated", severity: "critical", at: time(-8), notification: "rejected" },
          { kind: "resolved", severity: "critical", at: time(-4), notification: "expired" },
        ],
      }),
    );
    const heading = screen.getByRole("heading", { name: "Incident" }).parentElement!;
    expect(heading).toHaveTextContent("critical");
    expect(heading).toHaveTextContent("resolved");
    expect(fact("Began")).toBe("Dec 22, 2026, 09:20");
    expect(fact("Unusual for")).toBe("3 min");
    expect(fact("Resolved")).toBe("09:26:00, after 5 min");
    const events = part("What happened to it").getAllByRole("listitem");
    expect(events.map((li) => li.textContent)).toEqual([
      "09:21:00.000opened: minorDiscord was told",
      "09:22:00.000escalated: criticalDiscord refused the message",
      "09:26:00.000resolved: criticalDiscord was not told: over an hour late",
    ]);
  });

  it("gives the chaos fault behind it, and how soon the incident saw it", async () => {
    await opened(bare({ faults: [fault()] }));
    const truth = part("Chaos ground truth").getByRole("listitem");
    expect(truth).toHaveTextContent("Fault 7: db_outage on orders-db");
    expect(truth).toHaveTextContent("Injected09:19:00.000");
    expect(truth).toHaveTextContent("Healed09:20:00.000");
    expect(truth).toHaveTextContent("Started bythe demo");
    expect(truth).toHaveTextContent(
      "The incident took its first sign 2 min after the injection; 2 of its anomalies meet the fault.",
    );
  });

  it("says when a fault is still in place, and when two clocks disagree", async () => {
    await opened(
      bare({
        faults: [
          fault({ id: 7, ended_at: null, until: null, status: "running" }),
          fault({ id: 8, first_joined_at: time(-11.5) }),
        ],
      }),
    );
    const [running, early] = part("Chaos ground truth").getAllByRole("listitem");
    expect(running).toHaveTextContent("HealedStill in place");
    expect(early).toHaveTextContent("30 s before the injection: two clocks disagree");
  });

  it("says what an open one with no fault, no line and no unusual request does not have", async () => {
    await opened(bare({ status: "open", resolved_at: null }));
    expect(fact("Resolved")).toBe("Not yet");
    expect(screen.getByText(/^No chaos fault meets its anomalies/)).toBeInTheDocument();
    expect(screen.getByText("Discord not told yet")).toBeInTheDocument();
    expect(screen.getByText("No lines in its span.")).toBeInTheDocument();
    expect(screen.getByText("No unusual request.")).toBeInTheDocument();
    expect(screen.getByText("No error lines.")).toBeInTheDocument();
    expect(screen.queryByText(/^Lines unlike any/)).not.toBeInTheDocument();
  });

  it("has its services in the order they alerted, and the lines training never saw", async () => {
    await opened(
      bare({
        services: ["shop-orders", "shop-storefront"],
        error_services: ["shop-orders"],
        silent_services: ["shop-storefront"],
        unseen: [{ key: "shop-orders | error | order failed", lines: 12 }],
      }),
    );
    const [services, unseen] = part("Its services").getAllByRole("table");
    expect(rows(services!)).toEqual([
      ["orders", "1st", "Yes", "No"],
      ["storefront", "2nd", "No", "Yes"],
    ]);
    expect(rows(unseen!)).toEqual([["shop-orders | error | order failed", "12"]]);
  });

  it("has the templates its services wrote most, one by its number when its text is gone", async () => {
    await opened(
      bare({
        templates: [
          { template_id: 3, template: "order failed", lines: 1200 },
          { template_id: 9, template: null, lines: 4 },
        ],
      }),
    );
    expect(rows(part("What its services wrote most").getByRole("table"))).toEqual([
      ["order failed", "1,200"],
      ["Template 9, its text not stored", "4"],
    ]);
  });

  it("links its sample requests and error lines to their traces, which link back", async () => {
    const { router, user } = await opened(
      bare({
        sample_traces: [TRACE],
        sample_logs: [logLine(1, { trace_id: TRACE, message: "checkout started" })],
        error_logs: [
          logLine(2, { severity: "error", message: "order failed", trace_id: TRACE }),
          logLine(3, { severity: "fatal", message: "out of memory" }),
        ],
      }),
    );
    expect(rows(part("Sample requests").getByRole("table"))).toEqual([
      ["09:30:01.000", "storefront", "info", "checkout started"],
    ]);
    const errors = part("Error lines");
    expect(rows(errors.getByRole("table"))).toEqual([
      ["09:30:02.000", "storefront", "error", "order failed", "4bf92f35"],
      ["09:30:03.000", "storefront", "fatal", "out of memory", "none"],
    ]);

    server.use(http.get(at("/api/logs"), () => HttpResponse.json({ items: [], next: null })));
    await user.click(errors.getByRole("link", { name: new RegExp(`^The trace ${TRACE}`) }));
    expect(await screen.findByRole("heading", { name: "Trace" })).toBeInTheDocument();
    await user.click(within(screen.getByRole("main")).getByRole("link", { name: "Incident" }));
    expect(router.state.location.pathname).toBe(`/incidents/${LISTED.incident_id}`);
  });

  it("draws its timeline, whose table has the fault, each anomaly and what happened to it", async () => {
    const { user } = await opened(
      bare({
        faults: [fault()],
        anomalies: [
          anomaly(1),
          anomaly(2, { kind: "trace", trace_id: TRACE, start_at: time(-9.5), end_at: time(-9.49) }),
        ],
      }),
    );
    const figure = screen.getByRole("figure");
    expect(figure).toHaveTextContent(/The chaos fault \(hatched: .*\), each service's unusual/);
    expect(figure).not.toHaveTextContent(/Its first \d+ anomalies/);
    await user.click(within(figure).getByRole("button", { name: "Table" }));
    const table = within(figure).getByRole("table", { name: /^The incident's timeline/ });
    expect(rows(table).map((cells) => cells.slice(2).join(": "))).toEqual([
      expect.stringMatching(/^Chaos fault: Fault 7: db_outage\. On orders-db\./),
      expect.stringMatching(/^Chaos fault: Fault 7: after it was healed\./),
      expect.stringMatching(/^orders: orders: an unusual minute\. .*Score 12\.5, threshold 2\./),
      expect.stringMatching(/^orders: orders: an unusual request\. Trace 4bf92f35, 600 ms long/),
      expect.stringMatching(/^Incident: Open\. Opened 09:21:00\.000\. Resolved/),
      expect.stringMatching(/^Incident: Opened: minor\./),
    ]);
  });

  it("says when it has more anomalies than the timeline draws", async () => {
    await opened(bare({ anomalies: Array.from({ length: MAX_ANOMALIES }, (_, i) => anomaly(i)) }));
    expect(screen.getByRole("figure")).toHaveTextContent(/Each service's .* Its first 200 anom/);
  });
});

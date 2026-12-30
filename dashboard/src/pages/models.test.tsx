import { screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw/http";
import { describe, expect, it } from "vitest";
import { at as time, problem, template, type Schemas } from "@/test/data";
import { renderAt } from "@/test/render";
import { at, server } from "@/test/server";

type Model = Schemas["RegisteredModel"];
type Version = Schemas["ModelVersion"];

const DAY = 1440; // minutes

function version(n: number, fields: Partial<Version> = {}): Version {
  return {
    version: n,
    created_at: time(-10 * DAY + n),
    status: "READY",
    description: null,
    run_id: null,
    aliases: [],
    metrics: {},
    tags: {},
    ...fields,
  };
}

function model(fields: Partial<Model> = {}): Model {
  return {
    name: "shop_windows",
    description: null,
    updated_at: time(-10 * DAY),
    aliases: {},
    champion: null,
    versions: [],
    running: null,
    ...fields,
  };
}

/** Two versions, the older one the champion the detector runs. */
const BOTH = model({
  description: "Scores each service's minutes.",
  aliases: { champion: 1, challenger: 2 },
  champion: 1,
  running: { version: 1, since: time(-60), took: "swapped" },
  versions: [
    version(2, {
      aliases: ["challenger"],
      metrics: { test_f1: "0.9", dev_faults_caught: "9/9" },
      tags: { title: "PCA, more components", threshold: "3.5" },
    }),
    version(1, {
      aliases: ["champion"],
      metrics: { test_f1: "0.85" },
      tags: {
        title: "PCA",
        "threshold.shop-orders": "2",
        "threshold.shop-storefront": "4.4",
        baseline: `${time(-3 * DAY)} to ${time(-2 * DAY)}`,
        sha256: "ab12",
      },
    }),
  ],
});

function bin(service: string, fields: Partial<Schemas["SpreadBin"]> = {}): Schemas["SpreadBin"] {
  return {
    start_at: time(-60),
    service,
    minutes: 50,
    left_out: 10,
    median: 0.25,
    p95: 0.6,
    highest: 0.9,
    alerts: 0,
    versions: [1],
    ...fields,
  };
}

function event(n: number, fields: Partial<Schemas["ModelEvent"]> = {}): Schemas["ModelEvent"] {
  return {
    event_id: n,
    at: time(-n),
    model: "shop_windows",
    kind: "loaded",
    version: 1,
    sha256: null,
    previous: null,
    detail: null,
    ...fields,
  };
}

function run(n: number, fields: Partial<Schemas["Retraining"]> = {}): Schemas["Retraining"] {
  return {
    run_id: n,
    asked_by: "schedule",
    started_at: time(-n * DAY),
    ended_at: time(-n * DAY + 1.25),
    status: "nothing",
    detail: "2.0 hours of normal traffic to train on, and 24 are needed",
    results: [],
    ...fields,
  };
}

function runs(fields: Partial<Schemas["RetrainingPage"]> = {}): Schemas["RetrainingPage"] {
  return { items: [], next: null, waiting: null, ...fields };
}

/** The page's five routes; returns the queries of the drift, the events and the retrainings. */
function models({
  registered = [BOTH],
  templates = [template(1, { first_seen: time(-4 * DAY) })],
  drift = [bin("shop-storefront")],
  events = () => ({ items: [], next: null }),
  retrainings = () => runs(),
}: {
  registered?: Model[];
  templates?: Schemas["Template"][];
  drift?: Schemas["SpreadBin"][];
  events?: (cursor: string | null) => Schemas["ModelEventPage"];
  retrainings?: (cursor: string | null) => Schemas["RetrainingPage"];
} = {}) {
  const asked = {
    drift: [] as URLSearchParams[],
    events: [] as URLSearchParams[],
    retrainings: [] as URLSearchParams[],
  };
  server.use(
    http.get(at("/api/models"), () => HttpResponse.json({ items: registered })),
    http.get(at("/api/templates"), () =>
      HttpResponse.json({ since: time(-DAY), until: time(0), items: templates, next: null }),
    ),
    http.get(at("/api/drift/scores"), ({ request }) => {
      const query = new URL(request.url).searchParams;
      asked.drift.push(query);
      return HttpResponse.json({
        since: query.get("since") ?? time(-7 * DAY),
        until: query.get("until") ?? time(0),
        step_s: 3600,
        items: drift,
      } satisfies Schemas["ScoreDrift"]);
    }),
    http.get(at("/api/model-events"), ({ request }) => {
      const query = new URL(request.url).searchParams;
      asked.events.push(query);
      return HttpResponse.json(events(query.get("cursor")));
    }),
    http.get(at("/api/retrainings"), ({ request }) => {
      const query = new URL(request.url).searchParams;
      asked.retrainings.push(query);
      return HttpResponse.json(retrainings(query.get("cursor")));
    }),
  );
  return asked;
}

/** A model's card, once MLflow's answer is drawn. */
async function card(name = "shop_windows") {
  return within(await screen.findByRole("region", { name }));
}

/** A table's rows, each its header's and cells' words. */
function rows(table: HTMLElement): (string | null)[][] {
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) => [...row.children].map((cell) => cell.textContent));
}

describe("the Models page", () => {
  it("says MLflow cannot be reached in the registry's part, and shows the parts that do not need it", async () => {
    models();
    server.use(
      http.get(at("/api/models"), () =>
        HttpResponse.json(problem(503, "MLflow is not answering."), { status: 503 }),
      ),
    );
    await renderAt("/models");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("MLflow, the model registry, cannot be reached");
    expect(
      within(alert.parentElement ?? alert).getByRole("button", { name: "Try again" }),
    ).toBeInTheDocument();
    expect(await screen.findByText("Nothing is recorded yet.")).toBeInTheDocument();
    expect(screen.getAllByRole("alert")).toHaveLength(1); // drift and events answered
  });

  it("gives any other refusal in the API's words", async () => {
    models();
    server.use(
      http.get(at("/api/models"), () =>
        HttpResponse.json(problem(429, "Too many requests: wait 20 s."), { status: 429 }),
      ),
    );
    await renderAt("/models");
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many requests: wait 20 s.");
  });

  it("says when no model is registered", async () => {
    models({ registered: [] });
    await renderAt("/models");
    expect(await screen.findByText(/^No model is registered yet/)).toBeInTheDocument();
  });

  it("shows a model's champion and challenger, and that the detector runs the champion", async () => {
    models();
    await renderAt("/models");
    const windows = await card();
    expect(windows.getByText("The detector runs the champion, v1")).toBeInTheDocument();
    expect(windows.getByText("Scores each service's minutes.")).toBeInTheDocument();
    const facts = windows.getAllByRole("definition").map((dd) => dd.textContent);
    expect(facts.slice(0, 3)).toEqual([
      "v1, PCA",
      "v2, PCA, more components",
      "v1, swapped in Dec 22, 2026, 08:30",
    ]);
    expect(rows(windows.getByRole("table", { name: /its versions, the newest first$/ }))).toEqual([
      ["v2challenger", "PCA, more components", "Dec 12, 2026, 09:32", "0.9", "9/9", "3.5"],
      ["v1champion", "PCA", "Dec 12, 2026, 09:31", "0.85", "–", "storefront 4.4orders 2"],
    ]);
    expect(windows.getByText("ab12")).toBeInTheDocument(); // a tag the table does not show
  });

  it("compares the challenger with the champion, metric by metric", async () => {
    models();
    await renderAt("/models");
    const compared = (await card()).getByRole("table", { name: /champion v1 and challenger v2$/ });
    expect(rows(compared)).toEqual([
      ["F1, test", "0.85", "0.9", "+0.05"],
      ["Chaos faults caught, dev set", "–", "9/9", "–"],
    ]);
  });

  it("says what a model has none of", async () => {
    models({ registered: [model({ name: "shop_traces", versions: [version(1)] })] });
    await renderAt("/models");
    const traces = await card("shop_traces");
    expect(traces.getByText("No record of the detector running it")).toBeInTheDocument();
    const facts = traces.getAllByRole("definition").map((dd) => dd.textContent);
    expect(facts.slice(0, 3)).toEqual(["None", "None", "None recorded"]);
    expect(rows(traces.getByRole("table"))).toEqual([
      ["v1", "Version 1", "Dec 12, 2026, 09:31", "–"],
    ]);
    expect(traces.queryByRole("heading", { level: 4 })).not.toBeInTheDocument();
  });

  it("says when the detector runs a copy from a folder", async () => {
    models({
      registered: [model({ running: { version: null, since: time(-60), took: "loaded" } })],
    });
    await renderAt("/models");
    const windows = await card();
    expect(windows.getByText(/^The detector runs a copy from a folder/)).toBeInTheDocument();
    expect(windows.getByText(/^a copy from a folder, loaded at start Dec 22/)).toBeInTheDocument();
  });

  it("names the templates newer than the champion's training data", async () => {
    const newer = (n: number) =>
      template(n, { template: `new kind ${n}`, first_seen: time(-DAY + n) });
    models({ templates: [template(1, { first_seen: time(-4 * DAY) }), newer(2)] });
    const one = await renderAt("/models");
    const heading = "Templates newer than its training data";
    let about = (await screen.findByRole("heading", { name: heading })).parentElement!;
    expect(about).toHaveTextContent("v1 was trained on the lines from Dec 19, 2026, 09:30 to");
    expect(about).toHaveTextContent(/One template first appeared after that: .* its lines, and/);
    expect(within(about).getByRole("listitem")).toHaveTextContent("2: new kind 2");
    one.unmount();

    models({ templates: [newer(2), newer(3)] });
    await renderAt("/models");
    about = (await screen.findByRole("heading", { name: heading })).parentElement!;
    expect(about).toHaveTextContent(/2 templates first appeared after that: .* their lines, and/);
  });

  it("says when no template is newer than the champion's training data", async () => {
    models();
    await renderAt("/models");
    expect(await screen.findByText(/No template has appeared since/)).toBeInTheDocument();
  });

  it("lists the retrainings: who asked, how long, and what came of it", async () => {
    const asked = models({
      retrainings: (cursor) =>
        cursor === null
          ? runs({
              items: [
                run(1, {
                  asked_by: "admin",
                  status: "trained",
                  detail: "trained on 300.0 hours of normal traffic",
                  results: [
                    {
                      model: "shop_windows",
                      version: 2,
                      champion_version: 1,
                      passed: true,
                      why: "fewer false alarms",
                    },
                    {
                      model: "shop_traces",
                      version: 3,
                      champion_version: 2,
                      passed: false,
                      why: "missed a fault",
                    },
                  ],
                }),
                run(2, { asked_by: "hand" }),
              ],
              next: "r1",
            })
          : runs({
              items: [run(3, { status: "failed", detail: "it was cut off", ended_at: null })],
            }),
    });
    const { user } = await renderAt("/models");
    const table = await screen.findByRole("table", { name: "The retrainings, the newest first" });
    expect(rows(table)).toEqual([
      [
        "Dec 21, 2026, 09:30The admin, here, 1 min 15 s", // folded into it on a phone
        "The admin, here",
        "1 min 15 s",
        "shop_windows: v2 beat v1 and went on trialfewer false alarms" +
          "shop_traces: v3 did not beat v2missed a fault" +
          "trained on 300.0 hours of normal traffic",
      ],
      [
        "Dec 20, 2026, 09:30By hand, 1 min 15 s",
        "By hand",
        "1 min 15 s",
        "Trained nothing: too little to learn from" +
          "2.0 hours of normal traffic to train on, and 24 are needed",
      ],
    ]);
    await user.click(screen.getByRole("button", { name: "The next 10 retrainings" }));
    expect(await within(table).findByText("it was cut off")).toBeInTheDocument();
    expect(rows(table).at(-1)).toEqual([
      "Dec 19, 2026, 09:30The weekly timetable",
      "The weekly timetable",
      "–",
      "Failedit was cut off",
    ]);
    expect(asked.retrainings.at(-1)?.get("cursor")).toBe("r1");
    expect(screen.queryByRole("button", { name: /The next/ })).not.toBeInTheDocument();
  });

  it("lets the admin ask for one, once: it then says what does the work", async () => {
    let waiting: Schemas["RetrainingRequest"] | null = null;
    models({ retrainings: () => runs({ waiting }) });
    const answers = [
      () => HttpResponse.json(problem(503, "The database is not answering."), { status: 503 }),
      () => {
        waiting = { request_id: 7, at: time(0) };
        return HttpResponse.json(waiting, { status: 202 });
      },
    ];
    server.use(http.post(at("/api/retrainings"), () => answers.shift()!()));
    const { user } = await renderAt("/models", { user: { username: "admin", role: "admin" } });
    const button = await screen.findByRole("button", { name: "Retrain now" });
    expect(screen.getByText("No retraining has run yet.")).toBeInTheDocument();
    await user.click(button);
    expect(await screen.findByRole("alert")).toHaveTextContent("The database is not answering.");

    await user.click(button);
    expect(
      await screen.findByText(/^Asked for Dec 22, 2026, 09:30, and not begun/),
    ).toHaveTextContent(
      "a job looks for requests every five minutes. On a laptop, task ml:retrain does it.",
    );
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(button).toBeDisabled();
    expect(answers).toHaveLength(0);
  });

  it("offers no second one while one is at work", async () => {
    models({
      retrainings: () =>
        runs({ items: [run(0, { status: "running", detail: null, ended_at: null })] }),
    });
    await renderAt("/models", { user: { username: "admin", role: "admin" } });
    expect(await screen.findByText("At work")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retrain now" })).toBeDisabled();
    expect(screen.queryByText(/^Asked for/, { selector: "p" })).not.toBeInTheDocument();
  });

  it("shows a viewer that one is asked for, and no way to ask", async () => {
    models({ retrainings: () => runs({ waiting: { request_id: 7, at: time(0) } }) });
    await renderAt("/models");
    expect(await screen.findByText(/^Asked for Dec 22/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retrain now" })).not.toBeInTheDocument();
  });

  it("adds up each service's drift, and charts its median and its 95th percentile", async () => {
    models({
      drift: [
        bin("shop-storefront", { alerts: 1, highest: 1.5 }),
        bin("shop-storefront", { start_at: time(-120) }),
        bin("shop-orders", { minutes: 0, left_out: 60, median: null, p95: null, highest: null }),
      ],
    });
    const { user } = await renderAt("/models");
    const storefront = (await screen.findByText("alert outside chaos faults")).closest("li")!;
    expect(storefront).toHaveTextContent(
      "1 alert outside chaos faultsIn 100 normal minutes; highest 1.5×. 20 minutes in a fault's span left out.",
    );
    const orders = screen.getByText("alerts outside chaos faults").closest("li")!;
    expect(orders).toHaveTextContent("In 0 normal minutes; highest –. 60 minutes in a fault's");

    const [median, p95] = screen.getAllByRole("figure");
    expect(p95).toHaveTextContent("A busy minute: the 95th percentile");
    await user.click(within(median!).getByRole("button", { name: "Table" }));
    expect(rows(within(median!).getByRole("table"))).toEqual([
      ["Dec 22, 08:30–09:30", "0.25×", "–", "1×"],
      ["Dec 22, 07:30–08:30", "0.25×", "–", "1×"],
    ]);
  });

  it("asks for another span up to the same end, and says when it scored nothing in it", async () => {
    const asked = models({ drift: [] });
    const { user } = await renderAt("/models");
    expect(await screen.findByText("The detector scored nothing in this span.")).toBeVisible();
    const month = screen.getByRole("button", { name: "30 days" });
    await user.click(month);
    expect(month).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(asked.drift).toHaveLength(2));
    // Bins start on the reader's hours: India's are 330 minutes from UTC's.
    expect(asked.drift.map((query) => Object.fromEntries(query))).toEqual([
      { offset_min: "330" },
      { since: time(-30 * DAY), until: time(0), offset_min: "330" },
    ]);
  });

  it("lists what happened to the models, and why, the next page on its button", async () => {
    const asked = models({
      events: (cursor) =>
        cursor === null
          ? {
              items: [
                event(1, { kind: "refused", version: 3, detail: "its checksum differs" }),
                event(2, { kind: "swapped", previous: 1, version: 2 }),
                event(3, { kind: "promoted", previous: 1, version: 2, detail: "as good" }),
              ],
              next: "c1",
            }
          : { items: [event(4)], next: null },
    });
    const { user } = await renderAt("/models");
    const table = await screen.findByRole("table", {
      name: "The models' events, the newest first",
    });
    expect(rows(table).map((cells) => cells.slice(1))).toEqual([
      ["shop_windows", "Refused v3", "its checksum differs"],
      ["shop_windows", "Swapped v1 for v2", ""],
      ["shop_windows", "Made v2 the champion", "as good"],
    ]);
    await user.click(screen.getByRole("button", { name: "The next 20 events" }));
    expect(await within(table).findByText("Loaded v1 at start")).toBeInTheDocument();
    expect(asked.events.at(-1)?.get("cursor")).toBe("c1");
    expect(screen.queryByRole("button", { name: /The next/ })).not.toBeInTheDocument();
  });
});

import { screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw/http";
import { describe, expect, it } from "vitest";
import { at as time, problem, type Schemas } from "@/test/data";
import { renderAt } from "@/test/render";
import { at, server } from "@/test/server";

const week: Schemas["Scores"] = { since: time(-10_080), until: time(0), step_s: 3600, items: [] };
const templates: Schemas["TemplatePage"] = {
  since: time(-1440),
  until: time(0),
  items: [],
  next: null,
};
const events: Schemas["ModelEventPage"] = { items: [], next: null };

describe("the Models page", () => {
  it("says MLflow cannot be reached in the registry's part, and shows the parts that do not need it", async () => {
    server.use(
      http.get(at("/api/models"), () =>
        HttpResponse.json(problem(503, "MLflow is not answering."), { status: 503 }),
      ),
      http.get(at("/api/templates"), () => HttpResponse.json(templates)),
      http.get(at("/api/drift/scores"), () => HttpResponse.json(week)),
      http.get(at("/api/model-events"), () => HttpResponse.json(events)),
    );
    await renderAt("/models");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("MLflow, the model registry, cannot be reached");
    expect(
      within(alert.parentElement ?? alert).getByRole("button", { name: "Try again" }),
    ).toBeInTheDocument();
    expect(screen.getAllByRole("alert")).toHaveLength(1); // drift and events answered
  });
});

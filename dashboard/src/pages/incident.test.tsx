import { screen } from "@testing-library/react";
import { HttpResponse, http } from "msw/http";
import { describe, expect, it } from "vitest";
import { problem } from "@/test/data";
import { renderAt } from "@/test/render";
import { at, server } from "@/test/server";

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
});

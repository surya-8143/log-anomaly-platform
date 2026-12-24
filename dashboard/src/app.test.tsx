import { render, screen } from "@testing-library/react";
import { userEvent } from "@testing-library/user-event";
import { HttpResponse, http } from "msw/http";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { SignedIn } from "@/api/session";
import { health, incident } from "@/test/data";
import { at, server } from "@/test/server";

// On the page the API's paths need no origin; Node's fetch, which MSW answers, does.
vi.mock("@/api/client", async (original) => {
  const client = await original<typeof import("@/api/client")>();
  return { ...client, createApi: () => client.createApi(location.origin) };
});

const DEMO: SignedIn = {
  access_token: "a-token",
  token_type: "bearer",
  expires_in: 900,
  user: { username: "demo", role: "viewer" },
};

/** The page as a browser loads it at `path`: its session, cache and router are new. */
async function load(path: string) {
  window.history.replaceState(null, "", path);
  vi.resetModules();
  const { App } = await import("@/app");
  render(<App />);
  return userEvent.setup();
}

/** The Incidents page's list, once its code (a lazy route) and its answer have come. */
const theList = () =>
  screen.findByRole("table", { name: "Incidents, the newest first" }, { timeout: 15_000 });

const refused = () => new HttpResponse(null, { status: 401 });

beforeEach(() => {
  server.use(
    http.get(at("/api/health"), () => HttpResponse.json(health())),
    http.get(at("/api/incidents"), () => HttpResponse.json({ items: [incident(1)], next: null })),
    http.post(at("/api/auth/demo"), () => HttpResponse.json(DEMO)),
    http.post(at("/api/auth/logout"), () => new HttpResponse(null, { status: 204 })),
  );
});

describe("the app", { timeout: 40_000 }, () => {
  it("opens the page at its address when the refresh cookie still signs in", async () => {
    server.use(http.post(at("/api/auth/refresh"), () => HttpResponse.json(DEMO)));
    await load("/incidents");
    expect(screen.getByRole("status")).toHaveTextContent("Signing in…");
    expect(await theList()).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try the demo" })).not.toBeInTheDocument();
  });

  it("asks who it is when no cookie does, then opens the page the address names", async () => {
    server.use(http.post(at("/api/auth/refresh"), refused));
    const user = await load("/incidents");
    await user.click(await screen.findByRole("button", { name: "Try the demo" }));
    expect(await theList()).toBeInTheDocument();
    expect(location.pathname).toBe("/incidents");
  });

  it("never shows one signed-in user what another read", async () => {
    server.use(http.post(at("/api/auth/refresh"), refused));
    const user = await load("/incidents");
    await user.click(await screen.findByRole("button", { name: "Try the demo" }));
    await theList();
    await user.click(screen.getByRole("button", { name: "Sign out" }));

    // The next user's own list has not come yet: nothing of the last one's is shown.
    server.use(http.get(at("/api/incidents"), () => new Promise<Response>(() => {})));
    await user.click(await screen.findByRole("button", { name: "Try the demo" }));
    expect(await screen.findByText("Reading the incidents…")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});

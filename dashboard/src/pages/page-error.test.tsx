import { render, screen, within } from "@testing-library/react";
import { createMemoryRouter, type RouteObject } from "react-router";
import { RouterProvider } from "react-router/dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Layout } from "@/components/layout";
import { appContext } from "@/test/render";
import { PageError } from "./page-error";

function Throws(): never {
  throw new Error("the page broke");
}

// The frame and its pages' boundary as routes.tsx has them, with two pages that fail.
const routes: RouteObject[] = [
  {
    element: <Layout />,
    HydrateFallback: () => null,
    ErrorBoundary: PageError,
    children: [
      {
        ErrorBoundary: PageError,
        children: [
          {
            path: "gone",
            // Chrome's words for a page's code that is no longer on the server.
            lazy: () =>
              Promise.reject(
                new TypeError("Failed to fetch dynamically imported module: /assets/gone-x1.js"),
              ),
          },
          { path: "throws", Component: Throws },
        ],
      },
    ],
  },
];

function open(path: string) {
  const { wrap } = appContext();
  render(wrap(<RouterProvider router={createMemoryRouter(routes, { initialEntries: [path] })} />));
}

// React and React Router report a page that throws to the console: expected here.
beforeEach(() => void vi.spyOn(console, "error").mockImplementation(() => {}));
afterEach(() => vi.restoreAllMocks());

describe("a page that could not be shown", () => {
  it("says its code could not be fetched, inside the frame, with Reload and a way back", async () => {
    open("/gone");
    const alert = await screen.findByRole("alert");
    expect(
      within(alert).getByRole("heading", { name: "This page could not be shown" }),
    ).toBeInTheDocument();
    expect(alert).toHaveTextContent(
      /the dashboard may have been updated since this tab was opened/,
    );
    expect(within(alert).getByRole("button", { name: "Reload the page" })).toBeInTheDocument();
    expect(within(alert).getByRole("link", { name: "Back to the overview" })).toHaveAttribute(
      "href",
      "/",
    );
    expect(screen.getByRole("navigation", { name: "Pages" })).toBeInTheDocument(); // the frame stays
  });

  it("says a page failed while it was drawn, and what went wrong", async () => {
    open("/throws");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("It failed while it was being drawn.");
    expect(within(alert).getByText("the page broke")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Pages" })).toBeInTheDocument();
  });
});

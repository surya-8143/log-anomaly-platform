import { screen } from "@testing-library/react";
import { HttpResponse, http } from "msw/http";
import { describe, expect, it } from "vitest";
import type { SignedIn } from "@/api/session";
import { problem } from "@/test/data";
import { renderWith } from "@/test/render";
import { at, server } from "@/test/server";
import { SignIn } from "./sign-in";

const signedIn = (username: string, role: "admin" | "viewer"): SignedIn => ({
  access_token: "a-token",
  token_type: "bearer",
  expires_in: 900,
  user: { username, role },
});

describe("signing in", () => {
  it("names the tab, and signs in as the demo viewer", async () => {
    server.use(
      http.post(at("/api/auth/demo"), () => HttpResponse.json(signedIn("demo", "viewer"))),
    );
    const { session, user } = renderWith(<SignIn />, { user: null });
    expect(document.title).toBe("Sign in · Log anomaly platform");
    await user.click(screen.getByRole("button", { name: "Try the demo" }));
    await expect.poll(() => session.user()).toEqual({ username: "demo", role: "viewer" });
    expect(session.token()).toBe("a-token");
  });

  it("signs in as the admin with the username and password typed", async () => {
    const password = crypto.randomUUID(); // made here, so no test holds a password
    const sent: unknown[] = [];
    server.use(
      http.post(at("/api/auth/login"), async ({ request }) => {
        sent.push(await request.json());
        return HttpResponse.json(signedIn("admin", "admin"));
      }),
    );
    const { session, user } = renderWith(<SignIn />, { user: null });
    await user.type(screen.getByLabelText("Username"), "admin");
    await user.type(screen.getByLabelText("Password"), password);
    await user.click(screen.getByRole("button", { name: "Sign in as admin" }));
    await expect.poll(() => session.user()?.role).toBe("admin");
    expect(sent).toEqual([{ username: "admin", password }]);
  });

  it("says why a sign-in was refused, in the API's words", async () => {
    server.use(
      http.post(at("/api/auth/login"), () =>
        HttpResponse.json(problem(401, "Wrong username or password."), { status: 401 }),
      ),
    );
    const { session, user } = renderWith(<SignIn />, { user: null });
    await user.type(screen.getByLabelText("Username"), "admin");
    await user.type(screen.getByLabelText("Password"), crypto.randomUUID());
    await user.click(screen.getByRole("button", { name: "Sign in as admin" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong username or password.");
    expect(session.user()).toBeNull();
  });

  it("says when the API cannot be reached", async () => {
    server.use(http.post(at("/api/auth/demo"), () => HttpResponse.error()));
    const { user } = renderWith(<SignIn />, { user: null });
    await user.click(screen.getByRole("button", { name: "Try the demo" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The API cannot be reached.");
  });
});

import { act, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { renderAt } from "@/test/render";

// The frame every page sits in (ADR 0069), at an address with no page: it asks the API
// nothing.
describe("the frame", () => {
  it("names the tab after the page", async () => {
    await renderAt("/nowhere");
    expect(await screen.findByRole("heading", { name: "No such page" })).toBeInTheDocument();
    expect(document.title).toBe("No such page · Log anomaly platform");
  });

  it("offers Skip to content first, to the page", async () => {
    const { user } = await renderAt("/nowhere");
    await user.tab();
    const skip = screen.getByRole("link", { name: "Skip to content" });
    expect(skip).toHaveFocus();
    expect(skip).toHaveAttribute("href", "#main");
    expect(screen.getByRole("main")).toHaveAttribute("id", "main");
    expect(screen.getByRole("main")).toHaveAttribute("tabindex", "-1");
  });

  it("moves the focus to the page when another opens, not when its query changes", async () => {
    const { router, user } = await renderAt("/nowhere");
    await act(() => router.navigate("/elsewhere"));
    expect(screen.getByRole("main")).toHaveFocus();

    await user.click(screen.getByRole("radio", { name: "Dark" }));
    await act(() => router.navigate("/elsewhere?a=1"));
    expect(screen.getByRole("radio", { name: "Dark" })).toHaveFocus();
  });

  it("opens and closes the menu, and Escape gives the focus back to its button", async () => {
    const { user } = await renderAt("/nowhere");
    const button = screen.getByRole("button", { name: "Open the menu" });
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(document.getElementById("menu")).toHaveClass("hidden");

    await user.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(button).toHaveAccessibleName("Close the menu");
    expect(document.getElementById("menu")).not.toHaveClass("hidden");

    act(() => screen.getByRole("radio", { name: "Light" }).focus()); // somewhere in the menu
    await user.keyboard("{Escape}");
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(button).toHaveFocus();
  });

  it("switches the theme and keeps the choice in this browser", async () => {
    const { user } = await renderAt("/nowhere");
    await user.click(screen.getByRole("radio", { name: "Dark" }));
    expect(document.documentElement).toHaveClass("dark");
    expect(localStorage.getItem("theme")).toBe("dark");

    await user.click(screen.getByRole("radio", { name: "Light" }));
    expect(document.documentElement).not.toHaveClass("dark");
    expect(localStorage.getItem("theme")).toBe("light");

    await user.click(screen.getByRole("radio", { name: "System" }));
    expect(screen.getByRole("radio", { name: "System" })).toBeChecked();
    expect(localStorage.getItem("theme")).toBeNull(); // the system's light, here
    expect(document.documentElement).not.toHaveClass("dark");
  });

  it("names who is signed in", async () => {
    await renderAt("/nowhere");
    expect(screen.getByText("demo")).toBeInTheDocument();
    expect(screen.getByText("Viewer")).toBeInTheDocument();
  });
});

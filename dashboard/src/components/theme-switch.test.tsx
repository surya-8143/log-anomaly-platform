import { act, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { renderWith } from "@/test/render";
import { startTheme } from "@/theme";
import { ThemeSwitch } from "./theme-switch";

describe("the theme", () => {
  it("follows the system's while it is the choice, and another tab's choice", () => {
    const kept = window.matchMedia;
    const system = Object.assign(new EventTarget(), { matches: false });
    window.matchMedia = () => system as unknown as MediaQueryList;
    const systemTurns = (dark: boolean) => {
      system.matches = dark;
      system.dispatchEvent(new Event("change"));
    };
    const otherTabChooses = (theme: string | null) =>
      act(() => {
        window.dispatchEvent(new StorageEvent("storage", { key: "theme", newValue: theme }));
      });
    try {
      localStorage.setItem("theme", "light"); // an earlier visit's choice
      startTheme();
      renderWith(<ThemeSwitch />);
      expect(screen.getByRole("radio", { name: "Light" })).toBeChecked();
      systemTurns(true);
      expect(document.documentElement).not.toHaveClass("dark"); // the choice wins

      otherTabChooses(null);
      expect(screen.getByRole("radio", { name: "System" })).toBeChecked();
      expect(document.documentElement).toHaveClass("dark");
      systemTurns(false);
      expect(document.documentElement).not.toHaveClass("dark");

      otherTabChooses("dark");
      expect(screen.getByRole("radio", { name: "Dark" })).toBeChecked();
      expect(document.documentElement).toHaveClass("dark");
    } finally {
      window.matchMedia = kept;
    }
  });
});

import { describe, expect, it } from "vitest";
import { THEMES, darkFor, themeOf } from "./theme";

describe("the theme", () => {
  it("is the stored choice, or the system's", () => {
    expect(themeOf("light")).toBe("light");
    expect(themeOf("dark")).toBe("dark");
    expect(themeOf(null)).toBe("system");
    for (const other of ["system", "", "Dark", "blue"]) expect(themeOf(other)).toBe("system");
  });

  it("is dark when chosen, or when the system's is and the choice is the system's", () => {
    expect(darkFor("dark", false)).toBe(true);
    expect(darkFor("light", true)).toBe(false);
    expect(darkFor("system", true)).toBe(true);
    expect(darkFor("system", false)).toBe(false);
    expect(THEMES).toEqual(["light", "dark", "system"]);
  });
});

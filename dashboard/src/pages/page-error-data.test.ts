import { describe, expect, it } from "vitest";
import { errorText, isStaleCode } from "./page-error-data";

describe("a page that could not be shown", () => {
  it("knows its code could not be fetched, in each browser's words", () => {
    const chrome = new TypeError(
      "Failed to fetch dynamically imported module: http://localhost/assets/models-B2x.js",
    );
    const firefox = new TypeError("error loading dynamically imported module: /assets/x.js");
    const safari = new TypeError("Importing a module script failed.");
    for (const error of [chrome, firefox, safari]) expect(isStaleCode(error)).toBe(true);
    expect(isStaleCode(new TypeError("undefined is not a function"))).toBe(false);
    expect(isStaleCode("Importing a module script failed.")).toBe(false);
    expect(isStaleCode(null)).toBe(false);
  });

  it("says what went wrong in a line", () => {
    const answered = { status: 404, statusText: "Not Found", internal: true, data: "" };
    expect(errorText(answered)).toBe("404 Not Found");
    expect(errorText(new RangeError("Invalid time value"))).toBe("Invalid time value");
    expect(errorText(new Error(""))).toBe("Error");
    expect(errorText("plain")).toBe("plain");
  });
});

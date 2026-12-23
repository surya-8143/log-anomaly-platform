import { describe, expect, it } from "vitest";
import { ApiError, retryAtOnce, worthAgain } from "./client";

const problem = (status: number) =>
  new ApiError(status, { type: "about:blank", title: "", status, detail: "said", errors: null });
const noAnswer = new TypeError("Failed to fetch");

describe("asking again", () => {
  it("retries at once what got no answer, or a failure", () => {
    expect(retryAtOnce(noAnswer)).toBe(true);
    expect(retryAtOnce(new ApiError(502, undefined))).toBe(true); // a proxy's
    expect(retryAtOnce(problem(500))).toBe(true);
    expect(retryAtOnce(problem(504))).toBe(true);
  });

  it("does not retry a refusal, or a service the API says is down", () => {
    for (const status of [400, 401, 403, 404, 409, 422, 429, 499, 503])
      expect(retryAtOnce(problem(status)), String(status)).toBe(false);
  });

  it("offers Try again for all but a refusal of the request itself", () => {
    expect(worthAgain(noAnswer)).toBe(true);
    for (const status of [429, 500, 502, 503, 504])
      expect(worthAgain(problem(status)), String(status)).toBe(true);
    for (const status of [400, 401, 403, 404, 409, 422, 499])
      expect(worthAgain(problem(status)), String(status)).toBe(false);
  });
});

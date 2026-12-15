import { describe, expect, it } from "vitest";

import { loadConfig } from "../src/config.ts";

describe("loadConfig", () => {
  it("has defaults for running on the laptop", () => {
    expect(loadConfig({})).toEqual({
      host: "0.0.0.0",
      port: 8100,
      ordersUrl: "http://127.0.0.1:8101",
      ordersTimeoutMs: 2000,
      logLevel: "info",
      maxCarts: 10000,
      faultToken: "",
    });
  });

  it("reads every setting from the environment", () => {
    const config = loadConfig({
      HOST: "127.0.0.1",
      PORT: "8080",
      ORDERS_URL: "http://shop-orders:8101/",
      ORDERS_TIMEOUT_MS: "500",
      LOG_LEVEL: "warn",
      MAX_CARTS: "50",
      FAULT_TOKEN: "a-made-up-token-16",
    });
    expect(config).toEqual({
      host: "127.0.0.1",
      port: 8080,
      ordersUrl: "http://shop-orders:8101", // trailing slash dropped
      ordersTimeoutMs: 500,
      logLevel: "warn",
      maxCarts: 50,
      faultToken: "a-made-up-token-16",
    });
  });

  it.each([
    [{ PORT: "eighty" }, /PORT must be a whole number from 0 to 65535, got "eighty"/],
    [{ PORT: "70000" }, /PORT must be a whole number/],
    [{ ORDERS_TIMEOUT_MS: "0" }, /ORDERS_TIMEOUT_MS must be a whole number from 1/],
    [{ MAX_CARTS: "1.5" }, /MAX_CARTS must be a whole number/],
    [{ ORDERS_URL: "shop-orders:8101" }, /ORDERS_URL must use http or https/],
    [{ ORDERS_URL: "not a url" }, /ORDERS_URL must be a URL/],
    [{ LOG_LEVEL: "verbose" }, /LOG_LEVEL must be one of debug, info, warn, error, fatal/],
  ])("names the variable when %o is not valid", (env, message) => {
    expect(() => loadConfig(env)).toThrow(message);
  });

  it.each(["short-secret", "x".repeat(257)])(
    "refuses a fault token of the wrong length without showing it",
    (token) => {
      expect(() => loadConfig({ FAULT_TOKEN: token })).toThrow(
        `FAULT_TOKEN must be 16 to 256 characters, or empty to leave the fault hooks off; got ${token.length} characters`,
      );
    },
  );
});

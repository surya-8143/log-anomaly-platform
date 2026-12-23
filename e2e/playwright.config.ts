import { defineConfig } from "@playwright/test";

/**
 * The platform end to end in a browser (task 8.1, ADR 0073). deploy/tests/test_e2e.py
 * starts the stack as its own Compose project, then runs this with DASHBOARD_URL and the
 * stack's admin account in E2E_ADMIN_USERNAME and E2E_ADMIN_PASSWORD (`task test:e2e:ui`).
 */
export default defineConfig({
  testDir: "tests",
  outputDir: "test-results",
  // One run of the platform: chaos-controller runs one fault at a time, and a run takes
  // minutes, so one worker and no retry (a second try would start a second fault).
  workers: 1,
  retries: 0,
  // The longest wait for Start, the detect and resolve budgets (2 + 15 min), and room.
  timeout: 20 * 60_000,
  expect: { timeout: 15_000 },
  reporter: [["list"], ["html", { outputFolder: "playwright-report", open: "never" }]],
  reportSlowTests: null, // the one test is slow on purpose
  use: {
    baseURL: process.env["DASHBOARD_URL"],
    // The browser the machine has, so none is downloaded: Edge on the laptop, the Chrome
    // that GitHub's Ubuntu runners come with in CI.
    channel: process.platform === "win32" ? "msedge" : "chrome",
    headless: true,
    // As the dashboard's own tests: dates in en-US, the clock in IST (ADR 0064, 0071).
    locale: "en-US",
    timezoneId: "Asia/Kolkata",
    viewport: { width: 1280, height: 900 },
    // What a failure leaves to look at, in test-results/: every step's page, network and
    // console (`npx playwright show-trace`), and the last screen.
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
});

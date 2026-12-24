import { expect, test, type Locator } from "@playwright/test";

/**
 * A chaos run as a reader watches it in the dashboard (task 8.1, ADR 0073): sign in, start a
 * fault in the Chaos Lab, see it detected within the budget, and its incident resolved after
 * the fault healed. deploy/tests/test_e2e.py starts the stack and runs this once it is quiet
 * (no incident open), so the fault's anomalies open an incident of their own, unless an alarm
 * comes just before them: they join its incident then, which counts as detected (ADR 0043).
 */

// db_outage: shop-orders loses its database for 60 s. It opened its incident 23 to 48 s
// after the injection in campaign 4 and the Compose test (ADR 0043, 0045).
const SCENARIO = "Database outage";
const FAULT = "db_outage";
// From pressing Start to "Detected" on the page: ADR 0043's 60 s for the time to detect,
// with room for the injection, a slower machine and the page's 4 s between reads.
const DETECT_BUDGET_S = 120;
// An incident resolves once the detector has judged 3 minutes past its last anomaly
// (ADR 0041). Single database outages resolved 210 to 636 s after they healed (campaign
// 4, by hand, Phase 7's live run, this test's first run): the storefront's alerts in quiet
// minutes keep some open longer (ADR 0043). The budget starts about 30 s before the fault heals.
const RESOLVE_BUDGET_S = 15 * 60;
// The Chaos Lab's verdicts (chaos-lab-data.ts), which tell its status from others (a note).
const VERDICT = /Starting|Watching|Detected|Missed|Not judged|Not injected/;

function setting(name: string): string {
  const value = process.env[name];
  if (value === undefined || value === "") {
    throw new Error(`${name} is not set: deploy/tests/test_e2e.py sets it (task test:e2e)`);
  }
  return value;
}

/** The value of a page's fact (`<dt>term</dt><dd>value</dd>`) inside `scope`. */
function fact(scope: Locator, term: string): Locator {
  return scope.locator("dt", { hasText: new RegExp(`^${term}$`) }).locator("xpath=../dd");
}

/** A time of day written HH:MM:SS (and maybe .mmm), in seconds since midnight. */
function secondsOf(text: string): number {
  const found = /(\d{2}):(\d{2}):(\d{2})(?:\.(\d{3}))?/.exec(text);
  if (found === null) throw new Error(`no time of day in "${text}"`);
  const [, h, m, s, ms] = found;
  return Number(h) * 3600 + Number(m) * 60 + Number(s) + Number(ms ?? 0) / 1000;
}

/** A timing, in the HTML report's annotations and in the output pytest prints (-rP). */
function note(type: string, description: string): void {
  test.info().annotations.push({ type, description });
  console.log(`${type}: ${description}`);
}

test("a chaos run, from the Chaos Lab's Start to its incident's end", async ({ page }) => {
  await test.step("sign in as the admin", async () => {
    await page.goto("/");
    await page.getByLabel("Username").fill(setting("E2E_ADMIN_USERNAME"));
    await page.getByLabel("Password").fill(setting("E2E_ADMIN_PASSWORD"));
    await page.getByRole("button", { name: "Sign in as admin" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
    // The signed-in user, in the sidebar.
    await expect(page.getByText(setting("E2E_ADMIN_USERNAME"), { exact: true })).toBeVisible();
  });

  const fault = await test.step(`start ${SCENARIO} in the Chaos Lab`, async () => {
    await page.getByRole("link", { name: "Chaos Lab" }).click();
    const start = page.getByRole("button", { name: `Start ${SCENARIO}` });
    await expect(start).toBeEnabled({ timeout: 60_000 }); // no fault in place
    await start.click();
    await expect(page).toHaveURL(/[?&]fault=\d+/);
    return new URL(page.url()).searchParams.get("fault") ?? "";
  });
  const started = Date.now();
  const watched = page.getByRole("region", { name: `Fault ${fault}: ${SCENARIO}` });
  const verdict = watched.getByRole("status").filter({ hasText: VERDICT });

  const incident = await test.step("see it detected within the budget", async () => {
    await expect(verdict).toContainText(/Starting|Watching/);
    await expect(verdict).toContainText("Detected", { timeout: DETECT_BUDGET_S * 1000 });
    const words = await verdict.innerText();
    note(
      "detected",
      `${Math.round((Date.now() - started) / 1000)} s after Start: ${words.replace(/\s+/g, " ")}`,
    );
    const link = watched.getByRole("link", { name: /^[0-9a-f]{8}$/ }).first();
    await expect(link).toBeVisible();
    return (await link.getAttribute("href")) ?? "";
  });

  await test.step("open its incident, with the fault as its ground truth", async () => {
    await watched
      .getByRole("link", { name: /^[0-9a-f]{8}$/ })
      .first()
      .click();
    await expect(page).toHaveURL(incident);
    await expect(page.getByRole("heading", { level: 1, name: "Incident" })).toBeVisible();
    await expect(page.getByText(`Fault ${fault}: ${FAULT}`)).toBeVisible();
    // Major or critical, by shop-orders' error lines (ADR 0041); lowercase in the text, the
    // page capitalises it. It is minor until they come, if a weaker sign came first.
    await expect(page.locator("main header")).toContainText(/major|critical/i, {
      timeout: DETECT_BUDGET_S * 1000,
    });
  });

  await test.step("see the incident resolved after the fault healed", async () => {
    const header = page.locator("main header");
    await expect(header).toContainText(/resolved/i, { timeout: RESOLVE_BUDGET_S * 1000 });
    const truth = page.getByRole("listitem").filter({ hasText: `Fault ${fault}: ${FAULT}` });
    const healed = await fact(truth, "Healed").innerText();
    const resolved = await fact(page.locator("main"), "Resolved").innerText();
    let after = secondsOf(resolved) - secondsOf(healed);
    if (after < -12 * 3600) after += 24 * 3600; // across midnight
    expect(after, `healed ${healed}, resolved ${resolved}`).toBeGreaterThan(0);
    note("resolved", `${Math.round(after)} s after the fault healed (${healed} to ${resolved})`);
  });
});

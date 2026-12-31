import { expect, test } from "@playwright/test";

async function openReport(page) {
  await page.goto("/ask/");
  await page.getByLabel("Username").fill("browser-admin");
  await page.getByLabel("Password").fill("test-admin-fixture");
  await page.getByRole("button", { name: "Sign in" }).press("Enter");
  await page.getByRole("link", { name: "Metro Commerce" }).click();
  await page.getByRole("radio", { name: /Synthetic tiny 42 \/ A/ }).check();
  await page.getByRole("button", { name: "Open workspace" }).click();
  await page.getByRole("link", { name: "Reports", exact: true }).click();
  await page.getByRole("link", { name: "Net sales by city", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Net sales by city" })).toBeVisible();
}

test("manual report works without external requests and retains Chart through HTMX refresh", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 960 });
  const external = [];
  page.on("request", request => {
    if (new URL(request.url()).origin !== new URL(process.env.ANALYST_BROWSER_URL).origin) external.push(request.url());
  });

  await openReport(page);
  const table = page.getByRole("table", { name: "Net sales comparison by city in INR" });
  await expect(table.getByRole("row", { name: /Mumbai.*₹10,000.*₹7,200.*−₹2,800.*−28%/ })).toBeVisible();
  await expect(page.getByText(/As of 31 December 2025/)).toBeVisible();
  await page.getByText("Net sales definition", { exact: true }).press("Enter");
  await expect(page.getByText(/Refunds belong to the original order month/)).toBeVisible();

  const chart = page.getByRole("button", { name: "Chart", exact: true });
  await chart.press("Enter");
  await expect(chart).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("img", { name: /Net sales in INR by city/ })).toBeVisible();
  await expect.poll(() => page.locator("canvas").evaluate(canvas => Chart.getChart(canvas)?.data.labels)).toEqual(["Mumbai"]);
  await page.evaluate(() => { window.originalCanvas = document.querySelector("canvas"); });

  let resumePost;
  const release = new Promise(resolve => { resumePost = resolve; });
  await page.route("**/reports/net-sales/", async route => {
    if (route.request().method() === "POST") await release;
    await route.continue();
  });
  await page.getByLabel("Category").selectOption("electronics");
  const submission = page.waitForResponse(response =>
    response.request().method() === "POST" && response.request().headers()["hx-request"] === "true"
  );
  const run = page.getByRole("button", { name: "Run report" });
  await run.click();
  try {
    await expect(run).toBeDisabled();
    await expect(page.getByRole("status", { name: "" }).filter({ hasText: "Running report" })).toBeVisible();
  } finally {
    resumePost();
  }
  expect((await submission).status()).toBe(200);

  await expect(chart).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("heading", { name: "Mumbai net sales fell by ₹2,800" })).toBeFocused();
  await expect.poll(() => page.evaluate(() => Chart.getChart(window.originalCanvas) === undefined)).toBe(true);
  await expect.poll(() => page.locator("canvas").evaluate(canvas => Chart.getChart(canvas)?.data.labels)).toEqual(["Mumbai"]);
  expect(external).toEqual([]);
  await page.screenshot({ path: "test-results/net-sales-chart-1440.png" });

  await page.getByRole("button", { name: "Table" }).press("Enter");
  const region = page.getByRole("region", { name: "Net sales comparison by city in INR" });
  for (const width of [390, 768, 195]) {
    await page.setViewportSize({ width, height: 860 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    await expect(table).toBeVisible();
    if (width === 390) {
      expect(await region.evaluate(element => element.scrollWidth > element.clientWidth)).toBe(true);
      await page.screenshot({ path: "test-results/net-sales-table-390.png", fullPage: true });
      await region.focus();
      await page.keyboard.press("ArrowRight");
      await expect.poll(() => region.evaluate(element => element.scrollLeft)).toBeGreaterThan(0);
      await region.evaluate(element => { element.scrollLeft = 0; });
    }
  }
});

test.describe("report without scripting", () => {
  test.use({ javaScriptEnabled: false });

  test("ordinary filters submit and empty states are visible without JavaScript", async ({ page }) => {
    await openReport(page);
    await expect(page.getByRole("button", { name: "Chart", exact: true })).toBeHidden();
    await page.getByLabel("Compare with").selectOption("2025-01-01");
    await page.getByLabel("Report month").selectOption("2025-02-01");
    await page.getByRole("button", { name: "Run report" }).click();
    await expect(page.getByRole("heading", { name: "No completed orders match these filters" })).toBeVisible();
  });
});

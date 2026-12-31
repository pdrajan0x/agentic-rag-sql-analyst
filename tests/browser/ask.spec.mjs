import { expect, test } from "@playwright/test";

const question = "Which cities had the biggest decline in net sales in November 2025 versus October 2025?";

async function openAsk(page, username = "browser-admin", password = "test-admin-fixture") {
  await page.goto("/ask/");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).press("Enter");
  await page.getByRole("link", { name: "Metro Commerce" }).click();
  await page.getByRole("radio", { name: /Synthetic tiny 42 \/ A/ }).check();
  await page.getByRole("button", { name: "Open workspace" }).click();
  await expect(page.getByLabel("Question", { exact: true })).toBeVisible();
}

test("Ask focuses the checked result and answers a ranking clarification", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 860 });
  await openAsk(page);
  const prompt = page.getByLabel("Question", { exact: true });
  await prompt.fill(question);
  const fragment = page.waitForResponse(response =>
    response.request().method() === "POST" && response.request().headers()["hx-request"] === "true"
  );
  await page.getByRole("button", { name: "Run question" }).press("Enter");
  expect((await fragment).status()).toBe(200);
  const finding = page.getByRole("heading", { name: /Mumbai.*2,800/ });
  await expect(finding).toBeFocused();
  const table = page.getByRole("table", { name: "Question results" });
  await expect(table.getByRole("row", { name: /Mumbai.*10,000.*7,200/ })).toBeVisible();
  const evidence = page.getByRole("link", { name: "View evidence", exact: true });
  await evidence.press("Enter");
  const evidenceDialog = page.getByRole("dialog", { name: "Evidence", exact: true });
  await expect(evidenceDialog.getByText(/Refunds belong to the original order month/)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(evidence).toBeFocused();
  for (const width of [1440, 768, 195, 390]) {
    await page.setViewportSize({ width, height: 860 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
  }
  const region = page.getByRole("region", { name: "Question results" });
  await region.focus();
  await page.keyboard.press("ArrowRight");
  if (await region.evaluate(element => element.scrollWidth > element.clientWidth)) {
    await expect.poll(() => region.evaluate(element => element.scrollLeft)).toBeGreaterThan(0);
    await region.evaluate(element => { element.scrollLeft = 0; });
  }
  await page.screenshot({ path: "test-results/ask-result-390.png", fullPage: true });

  await prompt.fill("Best city?");
  await page.getByRole("button", { name: "Run question" }).press("Enter");
  await expect(page.getByRole("heading", { name: /How should I rank/ })).toBeFocused();
  await page.getByRole("button", { name: "Highest net sales", exact: true }).press("Enter");
  await expect(table.getByRole("row", { name: /Mumbai/ })).toBeVisible();
  await expect(prompt).toHaveValue("Best city?");
});

test("keyboard report workflow saves one snapshot and reopens current evidence", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 1440, height: 960 });
  await openAsk(page, "test-analyst", "test-analyst-fixture");
  const prompt = page.getByLabel("Question", { exact: true });
  await prompt.fill(question);
  let releaseAsk;
  const askGate = new Promise(resolve => { releaseAsk = resolve; });
  let submissions = 0;
  await page.route("**/ask/", async route => {
    if (route.request().method() === "POST") {
      submissions += 1;
      await askGate;
    }
    await route.continue();
  });
  const submit = page.getByRole("button", { name: "Run question" });
  await submit.press("Enter");
  try {
    await expect(submit).toBeDisabled();
    await submit.press("Enter");
    await submit.evaluate(button => button.form.requestSubmit());
  } finally {
    releaseAsk();
  }
  await expect(page.getByRole("heading", { name: /Mumbai.*2,800/ })).toBeFocused();
  expect(submissions).toBe(1);
  await page.unroute("**/ask/");

  const link = page.getByRole("link", { name: "View evidence", exact: true });
  const dialog = page.getByRole("dialog", { name: "Evidence", exact: true });
  let releaseEvidence;
  const evidenceGate = new Promise(resolve => { releaseEvidence = resolve; });
  const evidenceRoute = "**/runs/*/evidence/";
  await page.route(evidenceRoute, async route => {
    await evidenceGate;
    await route.continue().catch(() => {});
  });
  try {
    await link.press("Enter");
    await expect(dialog.getByText("Loading evidence…")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(link).toBeFocused();
  } finally {
    releaseEvidence();
  }
  await page.unroute(evidenceRoute);
  await expect(dialog).toBeHidden();
  await link.press("Enter");
  await expect(dialog.getByRole("heading", { name: /Net sales/ })).toBeVisible();
  // Reopen before the browser dispatches the previous close event.
  await link.evaluate(opener => {
    document.getElementById(opener.dataset.dialogOpen).close();
    opener.click();
  });
  await expect(dialog.getByRole("heading", { name: /Net sales/ })).toBeVisible();
  const close = dialog.getByRole("button", { name: "Close evidence" });
  await expect(close).toBeFocused();
  await submit.evaluate(button => button.focus());
  await expect(close).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(dialog.getByText("Technical trace", { exact: true })).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(close).toBeFocused();
  await page.screenshot({ path: "test-results/report-evidence-1440.png" });
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "Save report", exact: true }).press("Enter");
  await expect(page.getByText("Report saved.")).toBeVisible();
  const savedUrl = page.url();
  await page.getByRole("link", { name: "Back to reports" }).press("Enter");
  await page.locator(`a[href="${new URL(savedUrl).pathname}"]`).press("Enter");
  await expect(page.getByRole("heading", { name: /Mumbai.*2,800/ })).toBeVisible();
  await page.goBack();
  await expect(page.getByRole("heading", { name: "Reports", exact: true })).toBeVisible();
  await page.goForward();
  await expect(page.getByRole("heading", { name: /Mumbai.*2,800/ })).toBeVisible();
  await page.setViewportSize({ width: 390, height: 860 });
  await link.press("Enter");
  await expect(dialog.getByRole("heading", { name: /Net sales/ })).toBeVisible();
  const panel = await dialog.boundingBox();
  expect(Math.round(panel.width)).toBe(390);
  expect(Math.round(panel.height)).toBe(860);
  await page.screenshot({ path: "test-results/report-evidence-390.png" });
  await close.press("Enter");
  await expect(link).toBeFocused();
  await expect(page.locator("#run-evidence-dialog")).toHaveCount(1);
  await page.getByRole("link", { name: "Print view" }).press("Enter");
  await page.emulateMedia({ media: "print" });
  await expect(page.getByRole("table", { name: "Investigation result table" })).toContainText("7,200");
  await expect(page.getByRole("heading", { name: "Evidence", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Back to investigation" })).toBeHidden();
});

test("policy evidence and approval produce a historical return comparison", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 860 });
  await openAsk(page);
  const prompt = page.getByLabel("Question", { exact: true });
  await prompt.fill("What was the RET-ELEC policy on 24 November 2025?");
  await page.getByRole("button", { name: "Run question" }).press("Enter");
  await expect(page.getByRole("heading", { name: "Relevant policy passages" })).toBeFocused();
  await expect(page.getByText("Effective on 24 November 2025", { exact: false })).toBeVisible();
  await page.getByRole("link", { name: /Electronics return window \(v2/ }).press("Enter");
  await expect(page.getByRole("heading", { name: "Electronics return window" })).toBeVisible();
  await expect(page.getByRole("blockquote")).toContainText("seven calendar days");
  await page.getByRole("link", { name: "Review for rule approval" }).press("Enter");
  await page.getByLabel("Checkout category").selectOption("electronics");
  await page.getByLabel("Calendar days after delivery").fill("7");
  await page.getByRole("button", { name: "Approve rule", exact: true }).press("Enter");
  await expect(page.getByText("Return rule approved.")).toBeVisible();

  await page.goto("/ask/");
  await prompt.fill("How many approved return requests for November 2025 electronics orders in Mumbai were late?");
  await page.getByRole("button", { name: "Run question" }).press("Enter");
  await expect(page.getByText("1 late out of 2 eligible")).toBeVisible();
  await page.getByText("View applied policy evidence").press("Enter");
  await expect(page.getByRole("blockquote")).toBeVisible();
  for (const width of [1440, 768, 390, 195]) {
    await page.setViewportSize({ width, height: 860 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
  }
  await page.setViewportSize({ width: 390, height: 860 });
  await page.screenshot({ path: "test-results/policy-comparison-390.png", fullPage: true });
});

test("sales follow-up filters can be edited and cleared from the keyboard", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 860 });
  await openAsk(page);
  const prompt = page.getByLabel("Question", { exact: true });
  const run = page.getByRole("button", { name: "Run question" });
  await prompt.fill(question);
  await run.press("Enter");
  await expect(page.getByText("Selected cities: Mumbai")).toBeVisible();
  await prompt.fill("Electronics only");
  await run.press("Enter");
  await expect(page.getByText("October 2025 to November 2025 · electronics")).toBeVisible();
  await prompt.fill("Why did net sales fall?");
  await run.press("Enter");
  const components = page.getByRole("table", { name: "Observed changes in net sales" });
  await expect(components.getByRole("row", { name: /Net sales change.*2,800/ })).toBeVisible();
  await expect(components.getByRole("row", { name: /Unexplained accounting difference.*0/ })).toBeVisible();
  for (const width of [1440, 768, 390, 195]) {
    await page.setViewportSize({ width, height: 860 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
  }
  await page.setViewportSize({ width: 390, height: 860 });
  await page.screenshot({ path: "test-results/sales-followup-390.png", fullPage: true });
  await page.getByText("Edit or clear filters").press("Enter");
  await page.getByLabel(/^City/).selectOption("Mumbai");
  await page.getByRole("button", { name: "Apply filters" }).press("Enter");
  await expect(page.getByRole("heading", { name: /Mumbai.*2,800/ })).toBeFocused();
  await page.getByText("Edit or clear filters").press("Enter");
  await page.getByRole("button", { name: "Clear context" }).press("Enter");
  await expect(page.getByText("Conversation filters cleared.")).toBeFocused();
  await expect(page.getByRole("heading", { name: "Follow-up filters" })).toHaveCount(0);
});

test.describe("Ask without scripting", () => {
  test.use({ javaScriptEnabled: false });

  test("ordinary form submission displays the checked result", async ({ page }) => {
    await openAsk(page);
    await page.getByLabel("Question", { exact: true }).fill(question);
    await page.getByRole("button", { name: "Run question" }).press("Enter");
    await expect(page.getByRole("table", { name: "Question results" })).toContainText("7,200");
    await expect(page.getByRole("heading", { name: "Ask your data" })).toBeVisible();
    await page.getByRole("link", { name: "View evidence", exact: true }).press("Enter");
    await expect(page.getByRole("heading", { name: "Evidence", exact: true })).toBeVisible();
    await expect(page.getByRole("link", { name: "Back to investigation" })).toBeVisible();
  });
});

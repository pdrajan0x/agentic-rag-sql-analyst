import { expect, test } from "@playwright/test";

const question = "Which cities had the biggest decline in net sales in November 2025 versus October 2025?";

async function openAsk(page) {
  await page.goto("/ask/");
  await page.getByLabel("Username").fill("browser-admin");
  await page.getByLabel("Password").fill("test-admin-fixture");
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
  await page.getByText("View evidence").press("Enter");
  await expect(page.getByText("Reviewed query")).toBeVisible();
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

test.describe("Ask without scripting", () => {
  test.use({ javaScriptEnabled: false });

  test("ordinary form submission displays the checked result", async ({ page }) => {
    await openAsk(page);
    await page.getByLabel("Question", { exact: true }).fill(question);
    await page.getByRole("button", { name: "Run question" }).press("Enter");
    await expect(page.getByRole("table", { name: "Question results" })).toContainText("7,200");
    await expect(page.getByRole("heading", { name: "Ask your data" })).toBeVisible();
  });
});

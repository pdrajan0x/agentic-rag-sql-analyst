import { expect, test } from "@playwright/test";

async function openCatalog(page) {
  await page.goto("/catalog/");
  await page.getByLabel("Username").fill("browser-admin");
  await page.getByLabel("Password").fill("test-admin-fixture");
  await page.getByRole("button", { name: "Sign in" }).press("Enter");
  await expect(page.getByRole("heading", { name: "Data catalog" })).toBeVisible();
}

test("catalog search keeps keyboard focus and restores the filtered list", async ({ page }) => {
  await openCatalog(page);
  const query = page.getByLabel("Search catalog", { exact: true });
  await query.fill("vendor orders");
  const partial = page.waitForResponse((response) => response.request().headers()["hx-request"] === "true");
  await query.press("Enter");
  expect((await partial).status()).toBe(200);
  const orderLink = page.getByRole("link", { name: "Purchase orders", exact: true });
  await expect(orderLink).toBeVisible();
  await expect(query).toBeFocused();
  await expect(page.getByRole("link", { name: "Order lines", exact: true })).toHaveCount(0);
  await expect(page).toHaveURL(/q=vendor(?:%20|\+)orders/);
  await orderLink.press("Enter");
  await expect(page.getByRole("heading", { name: "Verified relationships" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Suppliers", exact: true })).toBeVisible();

  for (const width of [1440, 768, 390, 195]) {
    await page.setViewportSize({ width, height: 860 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    if (width === 1440 || width === 390) {
      await page.screenshot({ path: `test-results/catalog-${width}.png` });
    }
  }

  await page.goBack();
  await expect(query).toHaveValue("vendor orders");
  await expect(orderLink).toBeVisible();
  await query.fill("sku");
  await query.press("Enter");
  await expect(page.getByRole("link", { name: "Product variants", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Reviewed entries" })).toHaveCount(1);
  await expect(query).toHaveCount(1);
});

test.describe("catalog without JavaScript", () => {
  test.use({ javaScriptEnabled: false });

  test("filter and detail navigation work as ordinary links and GET forms", async ({ page }) => {
    await openCatalog(page);
    await page.getByLabel("Business area").selectOption("finance");
    await page.getByRole("button", { name: "Search", exact: true }).press("Enter");
    await expect(page).toHaveURL(/area=finance/);
    await page.getByRole("link", { name: "Successful refund allocations" }).press("Enter");
    await expect(page.getByRole("heading", { name: "Reviewed fields" })).toBeVisible();
    await page.getByRole("link", { name: "Back to catalog results" }).press("Enter");
    await expect(page.getByLabel("Business area")).toHaveValue("finance");
  });
});

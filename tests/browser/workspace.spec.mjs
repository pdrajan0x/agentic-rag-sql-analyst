import { expect, test } from "@playwright/test";

async function signIn(page) {
  await page.goto("/ask/");
  await page.getByLabel("Username").fill("browser-admin");
  await page.getByLabel("Password").fill("test-admin-fixture");
  await page.getByRole("button", { name: "Sign in" }).press("Enter");
  await expect(page.getByRole("heading", { name: "Ask your data" })).toBeVisible();
}

test("workspace shell, keyboard dialog and responsive layout", async ({ page }) => {
  await signIn(page);
  const opener = page.getByRole("link", { name: "Metro Commerce" });
  await opener.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog", { name: "Choose workspace" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Close" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toBeHidden();
  await expect(opener).toBeFocused();

  for (const width of [1440, 768, 390, 195]) {
    await page.setViewportSize({ width, height: 860 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    if (width === 1440 || width === 390) await page.screenshot({ path: `test-results/ask-${width}.png` });
  }

  await page.setViewportSize({ width: 390, height: 860 });
  await page.getByText("Menu", { exact: true }).press("Enter");
  await expect(page.getByRole("link", { name: "Settings", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
});

test("workspace access form updates through HTMX", async ({ page }) => {
  await signIn(page);
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  await page.getByRole("link", { name: "Access settings" }).click();
  await page.getByLabel("Username").fill("test-viewer");
  await page.getByLabel("Role").selectOption("analyst");
  const partial = page.waitForResponse((response) =>
    response.request().method() === "POST" && response.request().headers()["hx-request"] === "true"
  );
  await page.getByRole("button", { name: "Save access" }).click();
  expect((await partial).status()).toBe(200);
  await expect(page.getByRole("status")).toContainText("Workspace access updated.");
  await expect(page.getByRole("row", { name: "test-viewer Analyst" })).toBeVisible();
  await page.screenshot({ path: "test-results/access-1440.png" });
});

test.describe("ordinary browser navigation", () => {
  test.use({ javaScriptEnabled: false });

  test("login, workspace link and access form work without JavaScript", async ({ page }) => {
    await signIn(page);
    await page.getByRole("link", { name: "Metro Commerce" }).click();
    await expect(page.getByRole("heading", { name: "Choose workspace" })).toBeVisible();
    await page.getByRole("button", { name: "Open workspace" }).click();
    await page.getByRole("link", { name: "Settings", exact: true }).click();
    await page.getByRole("link", { name: "Access settings" }).click();
    await page.getByLabel("Username").fill("test-viewer");
    await page.getByLabel("Role").selectOption("viewer");
    await page.getByRole("button", { name: "Save access" }).click();
    await expect(page.getByRole("status")).toContainText("Workspace access updated.");
    await expect(page.getByRole("row", { name: "test-viewer Viewer" })).toBeVisible();
  });
});

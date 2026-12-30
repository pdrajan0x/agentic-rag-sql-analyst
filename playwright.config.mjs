import { defineConfig } from "@playwright/test";

if (!process.env.ANALYST_BROWSER_URL) {
  throw new Error("Run pytest -m browser to start the isolated Django test server.");
}

export default defineConfig({
  testDir: "tests/browser",
  workers: 1,
  reporter: "list",
  use: { baseURL: process.env.ANALYST_BROWSER_URL, trace: "retain-on-failure" },
});

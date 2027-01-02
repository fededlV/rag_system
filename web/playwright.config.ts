import { defineConfig } from "@playwright/test";

// `tests/integration/test_web_e2e.py` starts the service and runs these tests.
export default defineConfig({
  testDir: "e2e",
  globalSetup: "./e2e/global-setup.ts",
  forbidOnly: true,
  fullyParallel: true,
  workers: 2,
  retries: 0,
  timeout: 20_000,
  reporter: "list",
  use: {
    baseURL: process.env.E2E_URL ?? "http://127.0.0.1:8000",
    locale: "en-US",
    browserName: "chromium",
    // Kept in `test-results` for a person who reviews the design. The keys are never visible.
    screenshot: "on",
  },
});

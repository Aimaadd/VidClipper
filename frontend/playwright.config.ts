import { defineConfig, devices } from "@playwright/test";

/**
 * E2E tests against a running stack (frontend + API with FAKE_MEDIA=1).
 * The webServer is intentionally NOT managed here: CI starts the stack
 * before running `npm run e2e`. Locally, specs skip themselves when the
 * API's /healthz does not answer.
 */
export default defineConfig({
  testDir: "./e2e",
  // The clip flow legitimately waits up to 2 minutes for worker processing;
  // the per-test budget must exceed the longest expect timeout inside it.
  timeout: 180_000,
  retries: 1,
  reporter: "list",
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:3000",
    trace: "on-first-retry",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});

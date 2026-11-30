import { defineConfig } from "@playwright/test";

// Prevent automatic page snapshots containing account/recovery form values.
process.env.PLAYWRIGHT_NO_COPY_PROMPT = "1";

if (!/^vocare_e2e_[a-f0-9]+_test$/.test(process.env.VOCARE_E2E_DATABASE ?? "")) {
  throw new Error("Run through scripts/run_e2e.py with disposable services");
}
export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 120_000,
  expect: { timeout: 20_000 },
  reporter: "./e2e/safe-reporter.ts",
  outputDir: "test-results",
  use: {
    baseURL: process.env.VOCARE_E2E_ORIGIN,
    browserName: "chromium",
    locale: "zh-TW",
    timezoneId: "Asia/Taipei",
    viewport: { width: 1440, height: 1000 },
    serviceWorkers: "block",
    // Raw traces include network credentials and recovery URLs. Never record them.
    trace: "off", video: "off", screenshot: "off",
  },
});

import { defineConfig, devices } from "@playwright/test";

// UI contract tests use synthetic media and mocked API responses. Backend
// revision and real-render integration are covered separately in test_editor.py.
// Build first; do not race a shared dist rebuild against backend startup.
export default defineConfig({
  testDir: "./e2e", testMatch: "editor.e2e.ts", workers: 1,
  timeout: 60000, expect: { timeout: 10000 }, reporter: "list",
  use: { baseURL: "http://127.0.0.1:8789", trace: "retain-on-failure", screenshot: "only-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: { command: "node node_modules/vite/bin/vite.js preview --host 127.0.0.1 --port 8789 --strictPort", url: "http://127.0.0.1:8789", reuseExistingServer: false },
});

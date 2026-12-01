// @ts-check
const fs = require('fs');
const { defineConfig } = require('@playwright/test');

const USE_LOCAL_CHROME =
  !process.env.CI &&
  process.platform === 'darwin' &&
  fs.existsSync('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome');

module.exports = defineConfig({
  testDir: './tests/e2e',
  fullyParallel: false,
  workers: 1,
  timeout: 45000,
  expect: {
    timeout: 10000,
  },
  retries: process.env.CI ? 1 : 0,
  reporter: [['list']],
  use: {
    baseURL: 'http://127.0.0.1:18089',
    headless: true,
    viewport: { width: 1440, height: 900 },
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
    ...(USE_LOCAL_CHROME ? { channel: 'chrome' } : {}),
  },
  webServer: {
    command: 'python3 tests/e2e/ephemeral_server.py --port 18089',
    url: 'http://127.0.0.1:18089/api/setup/status',
    reuseExistingServer: false,
    timeout: 25000,
  },
});

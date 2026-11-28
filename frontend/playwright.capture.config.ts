import { defineConfig } from '@playwright/test'

// Real-browser E2E against the real backend: uvicorn + supervised stdio MCP pool + deterministic
// provider (no API credits) on a throw-away copy of the database, serving the production build.
const PORT = 8770
export default defineConfig({
  testDir: './e2e', testMatch: /.*.capture.ts/,
  timeout: 60_000,
  workers: 1,
  reporter: [['list']],
  use: { baseURL: `http://127.0.0.1:${PORT}`, screenshot: 'only-on-failure', trace: 'off' },
  webServer: {
    command: 'node e2e/start-server.mjs',
    url: `http://127.0.0.1:${PORT}/api/health`,
    reuseExistingServer: false,
    timeout: 120_000,
    env: { E2E_PORT: String(PORT) },
  },
})

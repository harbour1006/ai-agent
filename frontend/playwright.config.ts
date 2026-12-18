import { defineConfig } from '@playwright/test'
import { randomBytes } from 'node:crypto'
process.env.E2E_PASS ??= randomBytes(24).toString('hex')
export default defineConfig({
  captureGitInfo:{commit:false,diff:false}, testDir:'e2e', workers:1, timeout:60000,
  use:{baseURL:'http://127.0.0.1:15173',launchOptions:{executablePath:process.env.CHROMIUM_PATH},trace:'off',timezoneId:'UTC'},
  webServer:[
    {command:'cd .. && uv run python -m tests.portal_server',url:'http://127.0.0.1:18088/healthz'},
    {command:'vite --host 127.0.0.1 --port 15173',env:{API_ORIGIN:'http://127.0.0.1:18088'},url:'http://127.0.0.1:15173'},
  ],
})

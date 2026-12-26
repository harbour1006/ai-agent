import { defineConfig } from '@playwright/test'
import { randomBytes } from 'node:crypto'
import {mkdtempSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {backend, webPort} from './e2e/local'
const mode = process.env.PORTAL_EXERCISE
const site = '**/site.spec.ts'
const integrated = mode === '8h'
const subset = integrated || mode === 'ef' ? '**/tenant-finance.spec.ts' : mode === 'cd' ? '**/tenant-catalog.spec.ts' : mode === 'site' ? site : undefined
const baseURL=`http://127.0.0.1:${webPort}`
process.env.MT_ISOLATED_TENANT_ID = 'cfaf3b66-c11a-4dbd-9fe3-1b4360df44ec'
process.env.PORTAL_TEST_DIR ??= mkdtempSync(join(tmpdir(),'portal-8d-'))
process.env.E2E_MOCK_SECRET ??= randomBytes(32).toString('hex')
process.env.E2E_PASS ??= randomBytes(24).toString('hex')
export default defineConfig({
  captureGitInfo:{commit:false,diff:false}, testDir:'e2e',
  ...(subset ? {testMatch:subset} : {testIgnore:[site,'**/tenant-catalog.spec.ts','**/tenant-finance.spec.ts']}),
  workers:1, timeout:60000,
  use:{baseURL,launchOptions:{executablePath:process.env.CHROMIUM_PATH},trace:'off',timezoneId:'UTC'},
  webServer:[
    {command:'cd .. && uv run --offline python -m tests.portal_server',env:{PORTAL_8H:integrated?'1':'0',PORTAL_EXERCISE:integrated?'ef':mode === 'ef' || mode === 'cd' ? mode : 'seed'},url:`${backend}/healthz`},
    {command:`vite --host 127.0.0.1 --port ${webPort}`,env:{API_ORIGIN:backend},url:baseURL},
  ],
})

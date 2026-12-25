// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import App, { takeToken } from './App'
import { api } from './api'

beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {} }))
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  history.replaceState(null, '', '/')
})

function open(path: string) {
  render(<QueryClientProvider client={new QueryClient()}>
    <MemoryRouter initialEntries={[path]}><App /></MemoryRouter>
  </QueryClientProvider>)
}

it('takes the invitation token once and strips the URL before routing', () => {
  const token = crypto.randomUUID()
  history.replaceState(null, '', `/activate#token=${token}`)
  expect(takeToken()).toBe(token)
  expect(location.hash).toBe('')
  expect(takeToken()).toBeUndefined()
})

it('requires a new CSRF fetch for writes and exposes the error code', async () => {
  const csrf = crypto.randomUUID()
  const fetcher = vi.fn().mockResolvedValueOnce(Response.json({csrf_token: csrf}))
    .mockResolvedValueOnce(Response.json({error: {code:'invalid_credentials'}}, {status:401}))
  vi.stubGlobal('fetch', fetcher)
  await expect(api('/api/auth/login', {})).rejects.toMatchObject({code:'invalid_credentials'})
  expect(fetcher).toHaveBeenNthCalledWith(1, '/api/auth/csrf', expect.objectContaining({cache:'no-store'}))
  expect(fetcher.mock.calls[1][1].headers['X-CSRF-Token']).toBe(csrf)
})

it.each([
  ['customer', '/admin', false], ['finance', '/admin/users', false],
  ['operator', '/console', true], ['super_admin', '/console', true],
])('restores %s before rendering and denies the wrong area', async (role, path, manage) => {
  const fetcher = vi.fn(async () => Response.json({ role, username:'测试用户', business_open: true, permissions: manage ? ['manage_users'] : [] }))
  vi.stubGlobal('fetch',fetcher)
  open(path)
  expect(screen.queryByRole('navigation')).not.toBeInTheDocument()
  expect(await screen.findByText('无访问权限')).toBeVisible()
  expect(Boolean(screen.queryByText('账号管理'))).toBe(manage)
  expect(fetcher).toHaveBeenCalledTimes(1)
})

it('blocks duplicate login submissions and presents a safe throttle message', async () => {
  const user = userEvent.setup()
  let resolve!: (response: Response) => void
  const pending = new Promise<Response>(done => { resolve = done })
  const fetcher = vi.fn().mockResolvedValueOnce(Response.json({csrf_token:crypto.randomUUID()})).mockReturnValueOnce(pending)
  vi.stubGlobal('fetch',fetcher)
  open('/login')
  await user.type(screen.getByLabelText('用户名或邮箱'),'测试用户')
  await user.type(screen.getByLabelText('密码'),crypto.randomUUID())
  await user.dblClick(screen.getByRole('button',{name:'登录'}))
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2))
  resolve(Response.json({}, {status:429, headers:{'Retry-After':'60'}}))
  expect(await screen.findByText(/60 秒后重试/)).toBeVisible()
})

it('discards the private UI when a workspace call detects expiry', async () => {
  vi.stubGlobal('fetch',vi.fn().mockResolvedValueOnce(Response.json({role:'customer',username:'测试用户'}))
    .mockResolvedValueOnce(Response.json({}, {status:401})))
  open('/')
  expect(await screen.findByRole('button',{name:'登录'})).toBeVisible()
  expect(screen.queryByText('测试用户')).not.toBeInTheDocument()
})


it.each([
  ['platform_admin', '/admin/users'], ['platform_admin', '/admin/audit'],
  ['super_admin', '/platform'], ['super_admin', '/admin/customers'],
  ['operator', '/admin/users'], ['finance', '/admin/funds'],
  ['customer', '/platform'],
])('does not query a blocked workspace: %s %s', async (role, path) => {
  const fetcher = vi.fn(async () => Response.json({
    id: 'actor', username: '成员', role, tenant_id: role === 'platform_admin' ? null : 'north',
    business_open: false, permissions: role === 'super_admin' ? ['manage_users'] : [],
  }))
  vi.stubGlobal('fetch', fetcher)
  open(path)
  expect(await screen.findByText('无访问权限')).toBeVisible()
  expect(fetcher).toHaveBeenCalledTimes(1)
  expect(screen.queryByText('客户管理')).not.toBeInTheDocument()
  expect(screen.queryByText('资金管理')).not.toBeInTheDocument()
})

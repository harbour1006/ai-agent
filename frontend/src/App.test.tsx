// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import App from './App'
import { takeToken } from './takeToken'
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
  open('/workspace')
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

const exercise = {id:'actor', tenant_id:'tenant-a', username:'模拟账号', enterprise_open:true, business_open:false, permissions:['manage_users']}

it.each([['super_admin','/admin/orders'],['operator','/admin/usage'], ['finance','/admin/api-keys'],['customer','/console/models'],['customer','/console/funds']])('limits exercise navigation: %s %s', async (role, path) => {
  const fetcher = vi.fn(async () => Response.json({...exercise, role}))
  vi.stubGlobal('fetch', fetcher)
  open(path)
  expect(await screen.findByText('无访问权限')).toBeVisible()
  expect(fetcher).toHaveBeenCalledTimes(1)
  expect(screen.queryByText(/模型与售价|资金管理|经营报表|资金流水/)).toBeNull()
})

it('loads only enterprise grants for an exercise customer and clears them on back navigation', async () => {
  let account = {...exercise, role:'customer', customer_id:'a1', customer_name:'演练一号'}
  const fetcher = vi.fn(async (url:string) => Response.json(url.endsWith('key-summary')
    ? {self_service:false,active_keys:0,allowed_models:[]} : account))
  vi.stubGlobal('fetch', fetcher)
  open('/console')
  expect(await screen.findByText('演练一号')).toBeVisible()
  expect(await screen.findByText('企业授权')).toBeVisible()
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual(['/api/auth/me','/api/console/workspace','/api/console/key-summary'])
  account = {...account, id:'another', customer_id:'b1', tenant_id:'tenant-b', customer_name:'演练二号'}
  window.dispatchEvent(new PopStateEvent('popstate'))
  expect(await screen.findByText('演练二号')).toBeVisible()
  expect(screen.queryByText('演练一号')).toBeNull()
})

it('does not request activity, policy or balances in an exercise finance detail', async () => {
  const id = crypto.randomUUID()
  const fetcher = vi.fn(async (url:string) => Response.json(url.endsWith('/me')
    ? {...exercise, role:'finance', permissions:[]}
    : {id, name:'甲方一号', created_at:new Date().toISOString(), status:'active'}))
  vi.stubGlobal('fetch', fetcher)
  open('/admin/customers/' + id)
  expect(await screen.findByText('甲方一号')).toBeVisible()
  expect(screen.queryByText(/资金账户|余额|签发|查看 Key/)).toBeNull()
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual(['/api/auth/me', '/api/admin/customers/' + id])
})

it('ignores late 401 responses from an old tenant after the active account changes', async () => {
  let finish!: (reply: Response) => void
  const pending = new Promise<Response>(resolve => { finish = resolve })
  let account = {...exercise, role:'super_admin'}
  vi.stubGlobal('fetch', vi.fn(async (path: string) => path === '/api/auth/me' ? Response.json(account) : pending))
  open('/admin')
  expect(await screen.findByText('模拟账号')).toBeVisible()
  const stale = api('/api/admin/customers')
  account = {...account, id:'another', tenant_id:'tenant-b', username:'新账号'}
  window.dispatchEvent(new PopStateEvent('popstate'))
  expect(await screen.findByText('新账号')).toBeVisible()
  finish(Response.json({error:{code:'expired'}}, {status:401}))
  await expect(stale).rejects.toMatchObject({name:'AbortError'})
  expect(screen.getByText('新账号')).toBeVisible()
  expect(screen.queryByText('模拟账号')).toBeNull()
})

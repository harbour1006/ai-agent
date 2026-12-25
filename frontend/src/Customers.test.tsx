import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ConfigProvider } from 'antd'
import { api, type User } from './api'
import Customers from './Customers'

vi.mock('./api', async original => ({ ...await original<typeof import('./api')>(), api: vi.fn() }))
const request = vi.mocked(api)
const root = '/admin/customers'
const base = `/api${root}`
const row = { id: crypto.randomUUID(), name: '演示企业', created_at: '2026-12-01T10:00:00Z', status: 'active',
  balance: '-0.000001', reserved: '0.000000', available: '-0.000001' }
const usage = { from: '2026-12-01', to: '2026-12-01', as_of: row.created_at, requests: 2, completed: 1,
  prompt_tokens: 18, cached_tokens: 4, completion_tokens: 7, reasoning_tokens: 5, estimated: 1, missing: 1,
  net: '0.000035', trend: [{ date: '2026-12-01', requests: 2, tokens: 25 }] }
const detail = `${root}/${row.id}`
function Page({ role }: { role: User['role'] }) {
  const { pathname } = useLocation()
  const user: User = { role, id: 'actor', username: 'operator', display_name: '管理员', email: 'test@example.org',
    status: 'active', customer_id: null, customer_name: null, last_login_at: null, business_open: true, permissions: ['manage_users'] }
  return <Customers user={user} customerId={pathname === root ? undefined : row.id} />
}
function show(route: string, role: User['role'] = 'operator') {
  if (!window.matchMedia) vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {} }))
  const getStyle = window.getComputedStyle.bind(window)
  vi.spyOn(window, 'getComputedStyle').mockImplementation(element => getStyle(element))
  render(<ConfigProvider button={{ autoInsertSpace: false }} theme={{ token: { motion: false } }}>
    <MemoryRouter initialEntries={[route]}><QueryClientProvider client={new QueryClient()}>
      <Page role={role} />
    </QueryClientProvider></MemoryRouter>
  </ConfigProvider>)
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); request.mockReset() })

it('denies customer users before requesting any records', () => {
  show(detail, 'customer')
  expect(request).not.toHaveBeenCalled()
})

it('returns to the same page and search, keeping finance read-only even with create=1', async () => {
  request.mockImplementation(async path => path.includes('/usage') ? usage : path.includes('?') ? { items: [row], total: 21 } : row)
  show(`${root}?q=企业&page=2&status=active&create=1`, 'finance')
  fireEvent.click(await screen.findByText(row.name))
  expect(await screen.findByText('0.000035')).toBeVisible()
  expect(screen.getAllByText('-0.000001')).toHaveLength(2)
  expect(screen.getByText('50.00%')).toBeVisible()
  expect(screen.getAllByText('25')[0]).toBeVisible()
  expect(screen.queryByText(/Key|邀请登录|停用客户/)).toBeNull()
  fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-11-30' } })
  fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '2026-12-01' } })
  fireEvent.click(screen.getByText('查询'))
  await waitFor(() => expect(request).toHaveBeenCalledWith(`${base}/${row.id}/usage?from=2026-11-30&to=2026-12-01`))
  fireEvent.click(screen.getByText('返回客户列表'))
  expect(await screen.findByLabelText('搜索客户')).toHaveValue('企业')
  expect(screen.queryByText('新建客户')).toBeNull()
  expect(request).toHaveBeenLastCalledWith(`${base}?page=2&q=${encodeURIComponent('企业')}&status=active&page_size=20`)
  expect(request.mock.calls.every(([path, body]) => path.startsWith(base) && body === undefined)).toBe(true)
})

it('validates names and reuses the same operation identifier after an uncertain response', async () => {
  let attempts = 0
  request.mockImplementation(async (path, body) => {
    if (body && !attempts++) throw new Error()
    return path.includes('?') ? { items: [], total: 0 } : path.endsWith('/usage') ? usage : row
  })
  show(`${root}?create=1`)
  await screen.findByText('暂无客户')
  const name = screen.getByLabelText('客户名称')
  fireEvent.change(name, { target: { value: '  ' } })
  fireEvent.click(screen.getByText('确认创建'))
  await screen.findByText('请输入客户名称')
  fireEvent.change(name, { target: { value: ` ${row.name} ` } })
  fireEvent.click(screen.getByText('确认创建'))
  await screen.findByText(/未能确认结果/)
  fireEvent.click(screen.getByText('确认创建'))
  expect(await screen.findByText('邀请登录')).toHaveAttribute('href', `/admin/users?invite=${row.id}`)
  expect(screen.getByText('签发 Key')).toHaveAttribute('href', `/admin/api-keys?customer_id=${row.id}&issue=1`)
  const posts = request.mock.calls.filter(([, body]) => body)
  expect(posts).toHaveLength(2)
  expect(posts[0]).toEqual([base, { name: row.name }, { idempotencyKey: expect.any(String) }])
  expect(posts[1]).toEqual(posts[0])
})

it('asks for explicit confirmation and hides provisioning after disabling a customer', async () => {
  let status = 'active'
  request.mockImplementation(async (path, body) => {
    if (body) status = 'disabled'
    return path.endsWith('/usage') ? usage : { ...row, status }
  })
  show(detail)
  fireEvent.click(await screen.findByText('停用客户'))
  expect(screen.getByText(/不会中断已在途/)).toBeInTheDocument()
  expect(request.mock.calls.every(([, body]) => !body)).toBe(true)
  fireEvent.click(screen.getByText('确认停用'))
  await screen.findByText('启用客户')
  expect(request).toHaveBeenCalledWith(`${base}/${row.id}/disable`, {})
  expect(screen.queryByText('邀请登录')).toBeNull()
  expect(screen.queryByText('签发 Key')).toBeNull()
  expect(screen.getByText('查看 Key')).toHaveAttribute('href', `/admin/api-keys?customer_id=${row.id}`)
  fireEvent.click(screen.getByText('启用客户'))
  expect(screen.getByText(/仅未吊销/)).toBeInTheDocument()
})

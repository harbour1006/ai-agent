import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ConfigProvider } from 'antd'
import { api, type User } from './api'
import Overview from './Overview'

vi.mock('./api', () => ({ api: vi.fn() }))
const request = vi.mocked(api)
const summary = {
  from: '2026-04-01', to: '2026-04-01', as_of: '2026-03-31T16:01:00Z', timezone: 'Asia/Shanghai',
  requests: 4, completed: 3, prompt_tokens: 1000, completion_tokens: 21, cached_tokens: 170, reasoning_tokens: 8,
  estimated: 1, missing: 1, net: '-0.000001', trend: [{ date: '2026-04-01', requests: 4, tokens: 1021 }],
  active_customers: 1, customer_count: 5, enabled_customers: 4, key_count: 20, revoked_key_count: 3,
  recent_customers: [{ id: '42', name: '示例客户', status: 'active', created_at: '2026-02-01T16:00:00Z',
    balance: '0.010001', reserved: '0.01', available: '0.000001' }],
}
function show(role: User['role']) {
  const user: User = { id: 'actor', role, permissions: ['manage_users'], username: 'test', display_name: '测试',
    email: '', customer_id: null, customer_name: null, last_login_at: null, status: 'active' }
  const client = new QueryClient()
  render(<MemoryRouter><QueryClientProvider client={client}>
    <ConfigProvider button={{ autoInsertSpace: false }} theme={{ token: { motion: false } }}>
      <Overview user={user} />
    </ConfigProvider>
  </QueryClientProvider></MemoryRouter>)
}
afterEach(() => {
  cleanup()
  request.mockReset()
  vi.useRealTimers()
})

it('keeps exact amounts and separates input/output from cached and reasoning subsets', async () => {
  request.mockResolvedValue(summary)
  show('operator')
  expect(await screen.findByText('75%')).toBeVisible()
  expect(screen.getByText('1,021')).toBeVisible()
  expect(screen.getByText(/估算 1 笔 · 缺失 1 笔/)).toBeVisible()
  expect(screen.getByText('-0.000001')).toBeVisible()
  expect(screen.getByText('可用 ¥0.000001')).toBeVisible()
  expect(screen.getByText('示例客户')).toHaveAttribute('href', '/admin/customers/42')
  expect(screen.getByText('签发 Key')).toHaveAttribute('href', '/admin/api-keys?issue=1')
  expect(screen.getByText('账号管理')).toHaveAttribute('href', '/admin/users')
  fireEvent.click(screen.getByText('表格'))
  expect(within(screen.getByRole('table')).getByText('1,021')).toBeVisible()
})

it('hides all management shortcuts and Key details for finance and only reads overview', async () => {
  request.mockResolvedValue(summary)
  show('finance')
  expect(await screen.findByText('启用客户')).toBeVisible()
  expect(screen.queryByText(/Key|^新建客户$|账号管理/)).not.toBeInTheDocument()
  expect(request.mock.calls).toEqual([['/api/admin/overview']])
})

it('does not show all-missing usage as measured zero', async () => {
  request.mockResolvedValue({ ...summary, missing: 4, prompt_tokens: 0, completion_tokens: 0,
    trend: [{ date: summary.from, requests: 4, tokens: 0 }] })
  show('finance')
  fireEvent.click(await screen.findByRole('radio', { name: 'Token 用量' }))
  expect(screen.getByText('所选区间用量全部缺失')).toBeVisible()
  fireEvent.click(screen.getByText('表格'))
  expect(within(screen.getByRole('table')).getByText('—')).toBeVisible()
})

it('does not send overview requests for customers', () => {
  show('customer')
  expect(request).not.toHaveBeenCalled()
})

it('retries without falsely showing zero and guides creation when the first query is empty', async () => {
  request.mockRejectedValueOnce(new Error()).mockResolvedValue({ ...summary, requests: 0, completed: 0, missing: 0,
    recent_customers: [], customer_count: 0, trend: [{ date: summary.from, requests: 0, tokens: 0 }] })
  show('super_admin')
  fireEvent.click(await screen.findByText('重试'))
  expect(await screen.findByText('—')).toBeVisible()
  expect(screen.getByText('所选区间暂无请求记录')).toBeVisible()
  expect(screen.getByText(/创建首个客户/)).toHaveAttribute('href', '/admin/customers?create=1')
  fireEvent.click(screen.getByText('刷新'))
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3))
})

it('uses inclusive Shanghai dates across midnight and rejects custom ranges over 90 days', async () => {
  vi.setSystemTime(new Date(summary.as_of))
  request.mockResolvedValue(summary)
  show('operator')
  expect(await screen.findByText(/统计截至 2026-04-01 00:01:00/)).toBeVisible()
  fireEvent.click(screen.getByText('近 7 天'))
  await waitFor(() => expect(request).toHaveBeenLastCalledWith('/api/admin/overview?from=2026-03-26&to=2026-04-01'))
  fireEvent.click(screen.getByText('自定义'))
  fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-01-01' } })
  expect(screen.getByText(/最长 90 天/)).toBeVisible()
  expect(request).not.toHaveBeenCalledWith('/api/admin/overview?from=2026-01-01&to=2026-04-01')
  fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-01-02' } })
  await waitFor(() => expect(request).toHaveBeenLastCalledWith('/api/admin/overview?from=2026-01-02&to=2026-04-01'))
})

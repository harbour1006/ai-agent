import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ConfigProvider } from 'antd'
import { afterEach, expect, it, vi } from 'vitest'
import { api, type User } from './api'
import Usage from './Usage'

vi.mock('./api', async original => ({ ...await original<typeof import('./api')>(), api: vi.fn() }))
const request = vi.mocked(api)
const makeUser = (role: User['role']): User => ({
  id: 'actor', role, username: 'test', email: '', display_name: '', customer_id: null, customer_name: null,
  last_login_at: null, permissions: [], status: 'active',
})
function setup() {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {} }))
  const style = window.getComputedStyle.bind(window)
  vi.spyOn(window, 'getComputedStyle').mockImplementation(element => style(element))
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); request.mockReset() })
function show(role: User['role']) {
  setup()
  render(<ConfigProvider button={{ autoInsertSpace: false }} theme={{ token: { motion: false } }}><QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter><Usage user={makeUser(role)} /></MemoryRouter>
  </QueryClientProvider></ConfigProvider>)
}
const baseItem = {
  id: 'usage-1', customer_id: '11111111-1111-1111-1111-111111111111', customer_name: '演示企业',
  model: 'deepseek-v4.1-flash', stream: false, started_at: '2026-12-17T06:18:26Z', finished_at: '2026-12-17T06:18:27Z',
  outcome: 'completed', usage_source: 'upstream', needs_reconcile: false, prompt_tokens: 31, cached_tokens: 0,
  completion_tokens: 30, reasoning_tokens: 0, amount: '0.00030200',
}
const meta = { total: 1, page: 1, page_size: 20, date_from: '2026-12-15', date_to: '2026-12-21', generated_at: '2026-12-21T01:00:00Z' }

it('operator sees key fields but no cost/request id fields or filters', async () => {
  request.mockResolvedValue({ ...meta, financial: false, items: [{ ...baseItem, key_id: 'key-1', key_name: '演示 Key' }] })
  show('operator')
  await screen.findByText('演示 Key')
  expect(screen.getByLabelText('Key ID')).toBeInTheDocument()
  expect(screen.queryByLabelText('请求 ID')).not.toBeInTheDocument()
  expect(screen.queryByRole('columnheader', { name: '成本（元）' })).not.toBeInTheDocument()
  expect(screen.queryByRole('columnheader', { name: '请求 ID' })).not.toBeInTheDocument()
  expect(screen.getByText('0.00030200')).toBeInTheDocument()
  const url = request.mock.calls[0][0]
  expect(url).toMatch(/^\/api\/admin\/usage\?/)
  expect(url).toContain('date_from=')
  expect(url).not.toContain('key_id=')
  expect(url).not.toContain('request_id=')
})

it('finance sees cost and request id fields, filters, and loads role-filtered detail', async () => {
  const financeItem = {
    ...baseItem, request_id: 'req_a', upstream_request_id: 'up-1', upstream_model_reported: 'deepseek-v4.1-flash',
    sent_model: 'deepseek-v4.1-flash', channel_id: 'default', config_revision: 3, cost_amount: '0.00030200',
    price_input: '2.00000000', price_cached: '0.04000000', price_output: '8.00000000',
    cost_input: '2.00000000', cost_cached: '0.04000000', cost_output: '8.00000000',
  }
  request.mockImplementation(async url => {
    if (url === '/api/admin/usage/usage-1') return financeItem
    return { ...meta, financial: true, items: [financeItem] }
  })
  show('finance')
  await screen.findByText('req_a')
  expect(screen.getByLabelText('请求 ID')).toBeInTheDocument()
  expect(screen.queryByLabelText('Key ID')).not.toBeInTheDocument()
  expect(screen.getByRole('columnheader', { name: '成本（元）' })).toBeInTheDocument()
  expect(screen.queryByRole('columnheader', { name: 'Key' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('请求 ID'), { target: { value: 'req_a' } })
  fireEvent.click(screen.getByRole('button', { name: '查询' }))
  await waitFor(() => expect(request.mock.calls.some(call => call[0].includes('request_id=req_a'))).toBe(true))
  fireEvent.click(await screen.findByRole('button', { name: /查看用量 usage-1 详情/ }))
  await screen.findByText('内部请求 ID')
  expect(request.mock.calls.some(call => call[0] === '/api/admin/usage/usage-1')).toBe(true)
  expect(screen.getByText('上游请求 ID')).toBeInTheDocument()
  expect(screen.getAllByText('0.00030200').length).toBeGreaterThan(0)
})

it('rejects invalid UUID filter before requesting and denies customers', async () => {
  setup()
  request.mockResolvedValue({ ...meta, financial: true, items: [] })
  const { unmount } = render(<ConfigProvider button={{ autoInsertSpace: false }} theme={{ token: { motion: false } }}><QueryClientProvider client={new QueryClient()}>
    <MemoryRouter><Usage user={makeUser('finance')} /></MemoryRouter>
  </QueryClientProvider></ConfigProvider>)
  await screen.findByText('所选区间暂无用量的记录')
  const before = request.mock.calls.length
  fireEvent.change(screen.getByLabelText('客户 ID'), { target: { value: 'not-a-uuid' } })
  fireEvent.click(screen.getByRole('button', { name: '查询' }))
  expect(await screen.findByText('客户 ID 应为完整 UUID。')).toBeVisible()
  expect(request.mock.calls.length).toBe(before)
  unmount()
  request.mockReset()
  render(<MemoryRouter><Usage user={makeUser('customer')} /></MemoryRouter>)
  expect(screen.getByText('无访问权限')).toBeVisible()
  expect(request).not.toHaveBeenCalled()
})

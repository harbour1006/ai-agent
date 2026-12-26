import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ConfigProvider } from 'antd'
import { afterEach, expect, it, vi } from 'vitest'
import { api, ApiError, type User } from './api'
import Reports, { toBeijingIso, validSnapshotAmount } from './Reports'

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
function show(role: User['role'], initialTab: 'report' | 'balances' = 'report') {
  setup()
  render(<ConfigProvider button={{ autoInsertSpace: false }} theme={{ token: { motion: false } }}><QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter><Reports user={makeUser(role)} initialTab={initialTab} /></MemoryRouter>
  </QueryClientProvider></ConfigProvider>)
}
const baseSummary = {
  requests: 3, completed: 2, estimated: 1, missing: 1, pending_review: 1, unsettled: 0, unverified: 0,
  prompt_tokens: 62, cached_tokens: 0, completion_tokens: 60, charged: '0.000604', reversed: '0.000000',
  net_consumption: '0.000604', cross_day_charges: 0, cross_day_reversals: 0, unmatched_entries: 0,
  cost_coverage: '2/3', missing_cost: 1,
}
const group = {
  requests: 3, completed: 2, estimated: 1, missing: 1, prompt_tokens: 62, cached_tokens: 0, completion_tokens: 60,
  usage_amount: '0.00060400', net_consumption: '0.000604',
}
const report = (financial: boolean) => ({
  range: { from: '2026-12-15', to: '2026-12-20', start: '2026-12-14T16:00:00Z', end: '2026-12-20T16:00:00Z' },
  generated_at: '2026-12-21T01:00:00Z', data_updated_at: '2026-12-17T06:20:00Z', financial,
  summary: financial ? { ...baseSummary, known_cost: '0.00060400', estimated_profit: null, margin_rate: null } : baseSummary,
  daily: [{ date: '2026-12-17', ...group, ...(financial ? { known_cost: '0.00060400' } : {}) }],
  by_model: [{ model: 'deepseek-v4.1-flash', ...group, ...(financial ? { known_cost: '0.00060400' } : {}) }],
  by_customer: [{ customer_id: '11111111-1111-1111-1111-111111111111', customer_name: '演示企业', ...group, ...(financial ? { known_cost: '0.00060400' } : {}) }],
})
const balance = {
  account: 'default', generated_at: '2026-12-21T01:00:00Z', mock_enabled: true, snapshots: [],
  estimate: {
    as_of: '2026-12-21T01:00:00Z', observed_at: null, balance: null, consumed: '0.00060400', remaining: null,
    usage: { requests: 3, estimated: 1, pending_review: 1, missing_cost: 1, prompt_tokens: 62, cached_tokens: 0, completion_tokens: 60 },
    notes: ['非官方实时余额，仅为基于人工快照与本地估算成本的参考值。'],
  },
}

it('operator report hides cost/profit/balance and never calls upstream balance', async () => {
  request.mockResolvedValue(report(false))
  show('operator')
  await screen.findByText('2/3')
  expect(screen.getAllByText('0.000604', { selector: 'strong' }).length).toBeGreaterThan(0)
  expect(screen.queryByRole('tab', { name: '上游余额' })).not.toBeInTheDocument()
  expect(screen.queryByRole('columnheader', { name: '估算成本（元）' })).not.toBeInTheDocument()
  expect(screen.queryByText('毛利率')).not.toBeInTheDocument()
  expect(screen.getByText('按模型汇总')).toBeInTheDocument()
  expect(screen.getByText('演示企业')).toBeInTheDocument()
  expect(request.mock.calls.every(call => call[0].startsWith('/api/admin/reports/operations?'))).toBe(true)
})

it('finance sees profit gaps as 不适用 and can switch to balance with history/estimate', async () => {
  request.mockImplementation(async url => url.startsWith('/api/admin/upstream-balances') ? balance : report(true))
  show('finance')
  await screen.findAllByText('0.00060400')
  expect(screen.getAllByText('不适用').length).toBeGreaterThanOrEqual(2)
  expect(screen.getAllByRole('columnheader', { name: '估算成本（元）' }).length).toBe(3)
  fireEvent.click(screen.getByRole('tab', { name: '上游余额' }))
  await screen.findByText('估算值，非官方实时余额')
  expect(screen.getByText(/非官方实时余额，仅为基于人工快照/)).toBeInTheDocument()
  expect(screen.getByText('不可估算（需先录入快照）')).toBeInTheDocument()
  expect(screen.getByText('暂无上游余额快照')).toBeInTheDocument()
  expect(screen.getByText('隔离演示环境 · 模拟数据，不涉及真实资金')).toBeInTheDocument()
  expect(request.mock.calls.some(call => call[0] === '/api/admin/upstream-balances?account=default')).toBe(true)
})

it('validates snapshot input and prevents duplicate submission with one idempotency key', async () => {
  expect(validSnapshotAmount('0')).toBe(true)
  expect(validSnapshotAmount('10.500000')).toBe(true)
  expect(validSnapshotAmount('-1')).toBe(false)
  expect(validSnapshotAmount('1.1234567')).toBe(false)
  expect(toBeijingIso('2026-12-17T00:00')).toBe('2026-12-17T00:00:00+08:00')
  let resolvePost!: (value: unknown) => void
  const pending = new Promise(resolve => { resolvePost = resolve })
  request.mockImplementation(async (url, body) => {
    if (url === '/api/admin/upstream-balances' && body) return pending
    if (url.startsWith('/api/admin/upstream-balances')) return balance
    return report(true)
  })
  show('finance', 'balances')
  await screen.findByText('暂无上游余额快照')
  fireEvent.change(screen.getByLabelText('余额金额（元）'), { target: { value: '1.1234567' } })
  fireEvent.click(screen.getByRole('button', { name: '核对并录入' }))
  expect(await screen.findByText(/最多 6 位小数/)).toBeVisible()
  fireEvent.change(screen.getByLabelText('余额金额（元）'), { target: { value: '10.500000' } })
  fireEvent.change(screen.getByLabelText('观测时间（北京时间，可选）'), { target: { value: '2026-12-17T00:00' } })
  fireEvent.click(screen.getByRole('button', { name: '核对并录入' }))
  const dialog = await screen.findByRole('dialog')
  expect(dialog).toHaveTextContent('10.500000')
  const confirm = screen.getByRole('button', { name: '确认录入' })
  fireEvent.click(confirm)
  fireEvent.click(confirm)
  const calls = request.mock.calls.filter(call => call[0] === '/api/admin/upstream-balances' && call[1])
  expect(calls.length).toBe(1)
  expect(calls[0][1]).toEqual({ amount: '10.500000', observed_at: '2026-12-17T00:00:00+08:00' })
  expect(calls[0][2]).toEqual({ idempotencyKey: expect.any(String) })
  resolvePost({ snapshot: { id: 'snap-1', account: 'default', balance: '10.500000', observed_at: '2026-12-17T00:00:00+08:00', operator: 'actor', created_at: '2026-12-21T01:00:00Z' }, replayed: false })
  await screen.findByText('已录入上游余额快照：10.500000 元。')
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
})

it('shows uncertain snapshot result and retries with the original idempotency key', async () => {
  let attempts = 0
  request.mockImplementation(async (url, body) => {
    if (url === '/api/admin/upstream-balances' && body) {
      attempts += 1
      if (attempts === 1) throw new Error('timeout')
      return { snapshot: { id: 'snap-1', account: 'default', balance: '2', observed_at: '2026-12-21T01:00:00Z', operator: 'actor', created_at: '2026-12-21T01:00:00Z' }, replayed: true }
    }
    if (url.startsWith('/api/admin/upstream-balances')) return balance
    return report(true)
  })
  show('finance', 'balances')
  await screen.findByText('暂无上游余额快照')
  fireEvent.change(screen.getByLabelText('余额金额（元）'), { target: { value: '2' } })
  fireEvent.click(screen.getByRole('button', { name: '核对并录入' }))
  await screen.findByRole('dialog')
  fireEvent.click(screen.getByRole('button', { name: '确认录入' }))
  await screen.findByText(/结果待核实/)
  expect(screen.getByRole('button', { name: '按原标识核实' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '按原标识核实' }))
  await screen.findByText('已核实原记录，未重复录入快照。')
  const posts = request.mock.calls.filter(call => call[0] === '/api/admin/upstream-balances' && call[1])
  expect(posts.length).toBe(2)
  expect(posts[0][2]).toEqual(posts[1][2])
})

it('maps invalid snapshot errors', async () => {
  request.mockImplementation(async (url, body) => {
    if (url === '/api/admin/upstream-balances' && body) throw new ApiError(400, 'invalid_time', undefined, '观测时间不能晚于当前时间')
    if (url.startsWith('/api/admin/upstream-balances')) return balance
    return report(true)
  })
  show('finance', 'balances')
  await screen.findByText('暂无上游余额快照')
  fireEvent.change(screen.getByLabelText('余额金额（元）'), { target: { value: '2' } })
  fireEvent.click(screen.getByRole('button', { name: '核对并录入' }))
  await screen.findByRole('dialog')
  fireEvent.click(screen.getByRole('button', { name: '确认录入' }))
  await waitFor(() => expect(screen.getByText('观测时间不能晚于当前时间')).toBeVisible())
})

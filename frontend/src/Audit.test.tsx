import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ConfigProvider } from 'antd'
import { afterEach, expect, it, vi } from 'vitest'
import { api, type User } from './api'
import Audit from './Audit'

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
const page = {
  items: [
    { id: 'a1', created_at: '2026-12-21T01:00:00Z', operator: 'web.actor', action: 'reconcile.review', object_type: 'finding', object_id: 'finding-1', result: 'success', source: 'web', details: { conclusion: 'follow_up', reason: '核对后跟进' } },
    { id: 'a2', created_at: '2026-12-20T01:00:00Z', operator: 'e2e', action: 'balance.credit', object_type: 'ledger_entry', object_id: 'entry-1', result: 'success', source: 'cli', details: { amount_micro: 10000000 } },
    { id: 'a3', created_at: '2026-12-19T01:00:00Z', operator: 'old', action: 'key.issue', object_type: 'key', object_id: 'key-1', result: 'failure', source: null, details: {} },
  ],
  total: 3, page: 1, page_size: 20, date_from: '2026-12-15', date_to: '2026-12-21',
}

it('denies operators and customers before requesting audit data', () => {
  setup()
  for (const role of ['operator', 'customer'] as const) {
    const { unmount } = render(<MemoryRouter><Audit user={makeUser(role)} /></MemoryRouter>)
    expect(screen.getByText('无访问权限')).toBeVisible()
    expect(request).not.toHaveBeenCalled()
    unmount()
  }
})

it('finance queries filters, renders whitelisted details and marks unknown source', async () => {
  setup()
  request.mockResolvedValue(page)
  render(<ConfigProvider button={{ autoInsertSpace: false }} theme={{ token: { motion: false } }}><QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter><Audit user={makeUser('finance')} /></MemoryRouter>
  </QueryClientProvider></ConfigProvider>)
  await screen.findByText('追加差异复核')
  expect(screen.getByText('网页（web）')).toBeInTheDocument()
  expect(screen.getByText('CLI（cli）')).toBeInTheDocument()
  expect(screen.getByText('未知/历史')).toBeInTheDocument()
  expect(screen.getByText('核对后跟进')).toBeInTheDocument()
  expect(screen.getByText('金额（微元）')).toBeInTheDocument()
  expect(screen.getByText(/财务管理员仅可查看财务相关审计动作/)).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('动作'), { target: { value: 'reconcile.review' } })
  fireEvent.change(screen.getByLabelText('对象类型'), { target: { value: 'finding' } })
  fireEvent.change(screen.getByLabelText('操作人'), { target: { value: 'web.actor' } })
  fireEvent.change(screen.getByLabelText('结果'), { target: { value: 'success' } })
  fireEvent.click(screen.getByRole('button', { name: '查询' }))
  await waitFor(() => {
    const last = request.mock.calls[request.mock.calls.length - 1][0]
    expect(last).toContain('action=reconcile.review')
    expect(last).toContain('object_type=finding')
    expect(last).toContain('operator=web.actor')
    expect(last).toContain('result=success')
  })
})

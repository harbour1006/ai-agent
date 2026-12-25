import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ConfigProvider } from 'antd'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { api, ApiError, type User } from './api'
import ApiKeys from './ApiKeys'

vi.mock('./api', async original => ({ ...await original<typeof import('./api')>(), api: vi.fn() }))
const request = vi.mocked(api)
const customer = { id: crypto.randomUUID(), name: '演示企业', status: 'active' }
const row = {
  id: crypto.randomUUID(), name: '生产环境', customer_name: customer.name, customer_id: customer.id,
  customer_status: 'active', status: 'active', masked_key: '••••', allowed_models: ['*'], version: 'v1',
  rpm_limit: 60, concurrency_limit: 5, created_at: '2026-12-18T00:00:00Z',
}
const base = '/api/admin/api-keys'
const secret = '<API_KEY>'
function show(role: User['role'], { issue = false, key = row, replayed = false, conflict = false } = {}) {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {} }))
  const style = window.getComputedStyle.bind(window)
  vi.spyOn(window, 'getComputedStyle').mockImplementation(element => style(element))
  request.mockImplementation(async (url, body) => {
    if (url.endsWith('/model-options')) return { models: ['Model-A'] }
    if (url.endsWith(`/customers/${customer.id}`)) return customer
    if (url.startsWith(`${base}?`)) return { items: [key], total: 21, page_size: 20 }
    if (url === base && body && conflict) throw new ApiError(409, 'customer_policy_conflict')
    if (url === base && body) return { id: row.id, plaintext: replayed ? null : secret, replayed }
    if (url.endsWith('/usage')) return { requests: 0, trend: [], estimated: 0, missing: 0, as_of: row.created_at }
    return { items: [customer], total: 1 }
  })
  const client = new QueryClient()
  const actor: User = { role, ...(conflict && {directory_open:true,enterprise_open:true}), id: 'actor', display_name: '运营', username: 'test', email: '', customer_name: null,
    customer_id: null, last_login_at: null, permissions: [], status: 'active' }
  render(<ConfigProvider button={{ autoInsertSpace: false }} theme={{ token: { motion: false } }}>
    <MemoryRouter initialEntries={[`/admin/api-keys?customer_id=${customer.id}${issue ? '&issue=1' : ''}`]}>
      <QueryClientProvider client={client}><ApiKeys user={actor} /></QueryClientProvider>
    </MemoryRouter>
  </ConfigProvider>)
  return client
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); request.mockReset() })

it.each(['customer', 'finance'] as const)('blocks all requests by %s', role => {
  show(role, { issue: true })
  expect(request).not.toHaveBeenCalled()
})

it('requires explicit models, preselects the customer and keeps one-time plaintext out of caches', { timeout: 15000 }, async () => {
  const client = show('operator', { issue: true })
  fireEvent.change(await screen.findByLabelText('Key 名称'), { target: { value: '服务' } })
  expect(screen.queryByText(/授予全部/)).toBeNull()
  fireEvent.click(screen.getByText('确认签发'))
  await screen.findByText('请至少选择一个模型')
  fireEvent.mouseDown(screen.getByLabelText('允许模型'))
  fireEvent.click(await screen.findByText('Model-A'))
  fireEvent.click(screen.getByText('确认签发'))
  expect(await screen.findByTestId('issued-key')).toHaveTextContent(secret)
  expect(request).toHaveBeenCalledWith(base, { customer_id: customer.id, name: '服务', allowed_models: ['Model-A'], rpm_limit: 60, concurrency_limit: 5 }, { idempotencyKey: expect.any(String) })
  expect(JSON.stringify(client.getQueriesData({}))).not.toContain(secret)
  expect(client.getMutationCache().getAll()).toHaveLength(0)
  expect(screen.getByRole('button', { name: '确认关闭' })).toBeDisabled()
  fireEvent.click(screen.getByText('我已安全保存'))
  fireEvent.click(screen.getByText('确认关闭'))
  expect(screen.queryByTestId('issued-key')).toBeNull()
  expect(request.mock.calls.filter(([path]) => path.startsWith(`${base}?`)).every(([path]) => path.includes(customer.id))).toBe(true)
})

it('requires super admin confirmation for wildcard and handles replay without plaintext', async () => {
  show('super_admin', { issue: true, replayed: true })
  fireEvent.change(await screen.findByLabelText('Key 名称'), { target: { value: '服务' } })
  fireEvent.click(screen.getByText(/授予全部当前/))
  expect(screen.getByRole('button', { name: '确认签发' })).toBeDisabled()
  fireEvent.click(screen.getByText('确认授予全部模型权限'))
  fireEvent.click(screen.getByText('确认签发'))
  await screen.findByText(/明文无法找回/)
  expect(request).toHaveBeenCalledWith(base, expect.objectContaining({ allowed_models: ['*'] }), expect.anything())
  expect(screen.queryByTestId('issued-key')).toBeNull()
})

it.each([['*'], ['legacy']])('edits RPM without resubmitting existing %s permissions', async model => {
  show('operator', { key: { ...row, allowed_models: [model] } })
  fireEvent.click(await screen.findByText('编辑'))
  fireEvent.change(await screen.findByLabelText('RPM'), { target: { value: '90' } })
  fireEvent.click(screen.getByText('保存修改'))
  await waitFor(() => expect(request).toHaveBeenCalledWith(`${base}/${row.id}`, { version: 'v1', rpm_limit: 90 }, { method: 'PATCH' }))
})

it('allows only revocation and usage for disabled customers', async () => {
  show('operator', { key: { ...row, customer_status: 'disabled' } })
  await screen.findByText('客户已停用')
  expect(screen.getByRole('button', { name: '编辑' })).toBeDisabled()
  fireEvent.click(screen.getByText('吊销'))
  await screen.findByText(/不可恢复/)
  fireEvent.click(screen.getByText('确认吊销'))
  expect(request).toHaveBeenCalledWith(`${base}/${row.id}/revoke`, {})
})

it('keeps revoked keys read-only, rejects secret searches and shows an undefined completion rate for empty usage', async () => {
  show('operator', { key: { ...row, status: 'revoked' } })
  await screen.findByText('已吊销')
  expect(screen.queryByText('编辑')).toBeNull()
  expect(screen.queryByText('吊销')).toBeNull()
  const search = screen.getByPlaceholderText('Key 名称或内部 ID')
  fireEvent.change(search, { target: { value: secret } })
  fireEvent.keyDown(search, { key: 'Enter', keyCode: 13 })
  expect(request.mock.calls.some(([path]) => path.includes('API_KEY'))).toBe(false)
  fireEvent.click(screen.getByText('用量'))
  await screen.findByText(/完成率（按已记录请求）—/)
})

it('does not suggest revoking a Key when policy rejected issuance', async () => {
  show('super_admin', {issue:true, conflict:true})
  fireEvent.change(await screen.findByLabelText('Key 名称'), {target:{value:'测试'}})
  fireEvent.mouseDown(screen.getByLabelText('允许模型'))
  fireEvent.click(await screen.findByText('Model-A'))
  fireEvent.click(screen.getByText('确认签发'))
  expect(await screen.findByText(/客户管理 → 企业详情 → 编辑授权策略/)).toBeVisible()
  expect(screen.queryByText(/明文无法找回/)).toBeNull()
  expect(screen.queryByTestId('issued-key')).toBeNull()
})

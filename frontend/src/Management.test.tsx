import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ConfigProvider } from 'antd'
import { api, type User } from './api'
import Management from './Management'
import { MemoryRouter } from 'react-router-dom'

vi.mock('./api', async importOriginal => ({ ...await importOriginal<typeof import('./api')>(), api: vi.fn() }))
const request = vi.mocked(api)
const actor: User = {
  id: 'manager', role: 'super_admin', username: 'admin', display_name: '管理员', email: 'admin@example.org',
  customer_id: null, customer_name: null, status: 'active', business_open: true, permissions: ['manage_users'], last_login_at: null,
}
const target = { ...actor, id: 'other', username: 'other', display_name: '成员', role: 'customer' }
function show(view: 'users' | 'invitations', role: User['role'] = actor.role, route = '/') {
  if (!window.matchMedia) vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {} }))
  const getStyle = window.getComputedStyle.bind(window)
  vi.spyOn(window, 'getComputedStyle').mockImplementation(element => getStyle(element))
  const client = new QueryClient()
  render(<ConfigProvider button={{ autoInsertSpace: false }} theme={{ token: { motion: false } }}>
    <MemoryRouter initialEntries={[route]}><QueryClientProvider client={client}>
      <Management view={view} user={{ ...actor, role }} />
    </QueryClientProvider></MemoryRouter>
  </ConfigProvider>)
  return client
}
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  request.mockReset()
})

it.each(['customer', 'finance'] as const)('does not request private lists for %s', role => {
  show('users', role)
  expect(screen.getByText('无权访问')).toBeInTheDocument()
  expect(request).not.toHaveBeenCalled()
})

it('retries failed list requests and limits account actions to other customers for operators', async () => {
  request.mockRejectedValueOnce(new Error()).mockResolvedValue({ items: [actor, target], total: 2 })
  show('users', 'operator')
  fireEvent.click(await screen.findByText('重试'))
  expect(await screen.findByText('当前账号')).toBeVisible()
  fireEvent.click(screen.getByText('停用'))
  expect(request).toHaveBeenCalledTimes(2)
  fireEvent.click(screen.getByText('确认停用'))
  await screen.findByText('已停用账号')
  expect(request).toHaveBeenCalledWith('/api/admin/users/other/disable', {})
})

it('shows a reset link once without storing it in Query caches', async () => {
  const link = crypto.randomUUID()
  request.mockImplementation(async (_, body) => body ? { link } : { items: [target], total: 1 })
  const client = show('users')
  fireEvent.click(await screen.findByText('重置密码'))
  expect(request).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByText('确认重置密码'))
  const field = await screen.findByLabelText('一次性链接') as HTMLTextAreaElement
  expect(field.value === link).toBe(true)
  expect(request).toHaveBeenCalledWith('/api/admin/users/other/reset-link', {})
  fireEvent.click(screen.getByText('完成'))
  expect(screen.queryByLabelText('一次性链接')).not.toBeInTheDocument()
  expect(JSON.stringify(client.getQueriesData({})).includes(link)).toBe(false)
  expect(client.getMutationCache().getAll()).toHaveLength(0)
})

it('renders Beijing time and revokes only pending invitations after confirmation', async () => {
  const invite = { id: 'pending', username: 'member', user_id: 'other', status: 'pending', purpose: 'activate',
    created_at: '2026-01-01T22:00:00Z', expires_at: '2026-01-02T22:00:00Z' }
  request.mockResolvedValue({ items: [invite, { ...invite, id: 'used', status: 'used' }], total: 2 })
  show('invitations')
  fireEvent.click(await screen.findByText('撤销'))
  expect(screen.getAllByText('2026/01/02 06:00')).toHaveLength(2)
  expect(request).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByText('确认撤销'))
  await waitFor(() => expect(request).toHaveBeenCalledWith('/api/admin/invitations/pending/revoke', {}))
})

it('locks the exact customer on a preselected invitation and preserves it across errors', async () => {
  const id = crypto.randomUUID()
  let tries = 0
  request.mockImplementation(async (path, body) => {
    if (body) {
      if (!tries++) throw new Error()
      return { link: crypto.randomUUID() }
    }
    if (path.includes('customer-options')) return { items: [{ id: 'another', name: '同名' }, { id, name: '同名' }], total: 2 }
    return { items: [], total: 0 }
  })
  show('users', 'super_admin', `/admin/users?invite=${id}`)
  expect(await screen.findByText(id)).toBeInTheDocument()
  expect(screen.getByLabelText('角色')).toBeDisabled()
  for (const [label, value] of [['用户名', 'member'], ['邮箱', 'member@example.org'], ['显示名', '新成员']]) {
    fireEvent.change(screen.getByLabelText(label), { target: { value } })
  }
  fireEvent.click(screen.getByText('生成邀请链接'))
  await screen.findByText(/未能确认操作结果/)
  fireEvent.click(screen.getByText('生成邀请链接'))
  await screen.findByLabelText('一次性链接')
  expect(tries).toBe(2)
  expect(request).toHaveBeenCalledWith('/api/admin/invitations', expect.objectContaining({ role: 'customer', customer_id: id }))
})

it('binds an operator invitation to an existing customer', async () => {
  request.mockImplementation(async (path, body) => {
    if (body) return { link: crypto.randomUUID() }
    if (path.includes('customer-options')) return { items: [{ id: 'customer-id', name: '测试客户' }], total: 1 }
    return { items: [], total: 0 }
  })
  show('users', 'operator')
  fireEvent.click(await screen.findByText('新建邀请'))
  expect(screen.getByLabelText('角色')).toBeDisabled()
  const data = { username: 'member', email: 'member@example.org', display_name: '客户成员' }
  for (const [label, value] of [['用户名', data.username], ['邮箱', data.email], ['显示名', data.display_name]]) {
    fireEvent.change(screen.getByLabelText(label), { target: { value } })
  }
  fireEvent.mouseDown(screen.getByLabelText('所属客户'))
  fireEvent.click(await screen.findByText('测试客户'))
  fireEvent.click(screen.getByText('生成邀请链接'))
  await screen.findByLabelText('一次性链接')
  expect(request).toHaveBeenCalledWith('/api/admin/invitations', { ...data, role: 'customer', customer_id: 'customer-id' })
})

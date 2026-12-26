import '@testing-library/jest-dom/vitest'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import Router from './Router'
import { api } from './api'
import { takeToken } from './takeToken'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  history.replaceState(null, '', '/')
})

it.each([false, true])('does not look up identity on the homepage (signed in: %s)', async signedIn => {
  const fetcher = vi.fn(async () => signedIn ? Response.json({ username:'私有身份', role:'customer' }) : Response.json({}, {status:401}))
  vi.stubGlobal('fetch', fetcher)
  render(<MemoryRouter initialEntries={['/?tenant=other&role=operator']}><Router /></MemoryRouter>)
  expect(await screen.findByRole('heading', {level:1})).toHaveTextContent('企业模型 API')
  expect(screen.queryByText('私有身份')).toBeNull()
  expect(screen.getByRole('link', {name:/费用核对/})).toHaveAttribute('href','/pricing')
  expect(fetcher).not.toHaveBeenCalled()
})

it('discards slow private replies on return and resolves a new session on re-entry', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {} }))
  const user = userEvent.setup()
  let finish!: (reply: Response) => void
  const pending = new Promise<Response>(resolve => { finish = resolve })
  let id = '前一身份'
  const fetcher = vi.fn(async (url: string) => url === '/api/auth/me'
    ? Response.json({ id, username:id, tenant_id:id, role:'finance', business_open:false, permissions:[] }) : pending)
  vi.stubGlobal('fetch', fetcher)
  render(<MemoryRouter initialEntries={['/workspace']}><Router /></MemoryRouter>)
  expect(await screen.findByText(id, {}, { timeout: 8000 })).toBeVisible()
  const stale = api('/api/admin/customers')
  await user.click(screen.getByRole('link', {name:'返回官网'}))
  expect(await screen.findByText('企业开通')).toBeVisible()
  finish(Response.json({error:{code:'expired'}}, {status:401}))
  await expect(stale).rejects.toMatchObject({name:'AbortError'})
  expect(screen.queryByText(id)).toBeNull()
  id = '新身份'
  await user.click(screen.getAllByRole('link', {name:'登录控制台'})[0])
  expect(await screen.findByText(id)).toBeVisible()
  expect(fetcher.mock.calls.filter(([path]) => path === '/api/auth/me')).toHaveLength(2)
}, 12000)

it('keeps public anchors and removes reset credentials before rendering', () => {
  history.replaceState(null, '', '/docs/api#errors')
  expect(takeToken()).toBeUndefined()
  expect(location.hash).toBe('#errors')
  const value = crypto.randomUUID()
  history.replaceState(null, '', `/reset-password#token=${value}`)
  expect(takeToken()).toBe(value)
  expect(location.hash).toBe('')
})

it('reports clipboard rejection and resets the feedback on mode change', async () => {
  const user = userEvent.setup()
  vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValueOnce(new Error('blocked'))
  render(<MemoryRouter initialEntries={['/docs/api']}><Router /></MemoryRouter>)
  await user.click(await screen.findByRole('button',{name:'复制对话示例'}))
  expect(await screen.findByText(/复制失败/)).toBeVisible()
  await user.click(screen.getByRole('button',{name:'流式'}))
  expect(screen.queryByText(/复制失败/)).toBeNull()
})

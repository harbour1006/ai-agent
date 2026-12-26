import '@testing-library/jest-dom/vitest'
import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import Router from './Router'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it('ignores identity hints and keeps the display list local', async () => {
  const fetcher = vi.fn()
  vi.stubGlobal('fetch', fetcher)
  render(<MemoryRouter initialEntries={['/models?tenant=other&role=admin']}><Router /></MemoryRouter>)
  expect(await screen.findByText(/共/, { selector: 'span[role=status]' })).toHaveTextContent('共 87 个模型')
  expect(screen.getAllByRole('article')).toHaveLength(12)
  expect(screen.getByRole('link', {name:'登录企业控制台'})).toHaveAttribute('href','/workspace')
  expect(screen.getByText(/不代表已接入或可调用/)).toBeVisible()
  expect(fetcher).not.toHaveBeenCalled()
})

it('intersects filters, preserves prefixes and clears search separately', async () => {
  const user = userEvent.setup()
  render(<MemoryRouter initialEntries={['/models']}><Router /></MemoryRouter>)
  const input = await screen.findByRole('searchbox')
  await user.type(input, '  aitc- ')
  await user.click(screen.getByRole('button', { name: 'MiniMax' }))
  expect(within(screen.getByRole('article')).getByRole('heading')).toHaveTextContent('AITC-Minimax-M2.5')
  await user.click(screen.getByRole('button', { name: '清空搜索' }))
  expect(screen.getAllByRole('article')).toHaveLength(8)
  await user.click(screen.getByRole('button', { name: '语音合成' }))
  expect(screen.getByText('没有找到匹配的模型')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '重置筛选' }))
  expect(input).toHaveFocus()
  expect(screen.getAllByRole('article')).toHaveLength(12)
})

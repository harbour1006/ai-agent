import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ConfigProvider } from 'antd'
import { afterEach, expect, it, vi } from 'vitest'
import { api, type User } from './api'
import Reconciliation, { parseManifest, validReviewReason } from './Reconciliation'

if (typeof File !== 'undefined' && !File.prototype.text) {
  Object.defineProperty(File.prototype, 'text', {
    configurable: true,
    value: function () {
      return new Promise<string>((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => resolve(String(reader.result))
        reader.onerror = () => reject(reader.error)
        reader.readAsText(this)
      })
    },
  })
}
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
function show(role: User['role'], path = '/admin/reconciliation', ef = false) {
  setup()
  render(<ConfigProvider button={{ autoInsertSpace: false }} theme={{ token: { motion: false } }}><QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter initialEntries={[path]}><Reconciliation user={{...makeUser(role),reports_open:ef}} /></MemoryRouter>
  </QueryClientProvider></ConfigProvider>)
}
const summary = {
  environment: 'demo', matched_count: 2, paired_count: 2, adjacent_count: 0, estimated_count: 1,
  not_forwarded_count: 0, issues: { missing_id: 1 }, review_count: 1, error_count: 0, charge_coverage: 'start_unknown',
}
const run = {
  id: 'run-1', date: '2026-12-17', period_start: '2026-12-16T16:00:00Z', period_end: '2026-12-17T16:00:00Z',
  status: 'completed', previous_run_id: null, rules_version: 'daily-v2-sent-model',
  started_at: '2026-12-17T16:00:00Z', finished_at: '2026-12-17T16:00:01Z', summary,
  environment: 'demo', source_scope: 'all', source_digest: 'digest-1',
}
const finding = {
  id: 'finding-1', type: 'missing_id', severity: 'review', request_id: 'req_demo_c',
  upstream_request_id: null, customer_id: '11111111-1111-1111-1111-111111111111', key_id: 'key-1',
  model: 'deepseek-v4.1-flash', details: { local: { prompt_tokens: 0, outcome: 'upstream_timeout' }, reasons: ['incomplete_usage'] },
  created_at: '2026-12-17T16:00:01Z', reviews: [], review: null,
}
const detail = { ...run, findings: [finding] }
const runPage = { items: [run], total: 1, page: 1, page_size: 20, date_from: '2026-12-15', date_to: '2026-12-21' }
const emptyRuns = { items: [], total: 0, page: 1, page_size: 20, date_from: '2026-12-15', date_to: '2026-12-21' }

it('parses complete manifests and validates review reasons', () => {
  const parsed = parseManifest(JSON.stringify({ date: '2026-12-17', scope: 'all', complete: true, total: 2, pages: ['page.json'] }))
  expect(parsed.manifest).toEqual({ date: '2026-12-17', scope: 'all', complete: true, total: 2, pages: ['page.json'] })
  expect(parseManifest('not json').error).toContain('JSON')
  expect(parseManifest(JSON.stringify({ date: '2026-12-17', scope: 'all', complete: true, total: -1, pages: ['page.json'] })).error).toBeTruthy()
  expect(validReviewReason('核对导出并跟进')).toBe(true)
  expect(validReviewReason('   ')).toBe(false)
  expect(validReviewReason('bearer token abc')).toBe(false)
  expect(validReviewReason('超'.repeat(161))).toBe(false)
})

it('operator sees redacted runs and finding types without upload or review controls', async () => {
  const redactedRun = { ...run }
  delete (redactedRun as { environment?: string }).environment
  delete (redactedRun as { source_scope?: string }).source_scope
  delete (redactedRun as { source_digest?: string }).source_digest
  request.mockImplementation(async url => {
    if (url === '/api/admin/reconciliation/runs/run-1') return {
      ...redactedRun, finding_types: [{ type: 'missing_id', severity: 'review', count: 1 }], findings: [],
    }
    if (url.startsWith('/api/admin/reconciliation/runs?')) return { ...runPage, items: [redactedRun] }
    throw new Error(`unexpected ${url}`)
  })
  show('operator')
  await screen.findByText('脱敏摘要')
  expect(screen.queryByLabelText('选择 manifest.json')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /复核/ })).not.toBeInTheDocument()
  expect(screen.getByText(/运营只读脱敏视图/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('link', { name: '查看详情' }))
  await screen.findByText('运营只读脱敏摘要')
  expect(screen.getByText('缺少请求标识')).toBeInTheDocument()
  expect(screen.queryByText('req_demo_c')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /复核/ })).not.toBeInTheDocument()
  expect(request.mock.calls.every(call => call[0].startsWith('/api/admin/reconciliation/runs'))).toBe(true)
})

it('finance review appends a conclusion only after explicit confirmation', async () => {
  request.mockImplementation(async (url, body) => {
    if (url === '/api/admin/reconciliation/findings/finding-1/review' && body) {
      return { reviewed: 'finding-1', run_id: 'run-1', conclusion: 'no_adjustment' }
    }
    if (url === '/api/admin/reconciliation/runs/run-1') return detail
    if (url.startsWith('/api/admin/reconciliation/runs?')) return runPage
    throw new Error(`unexpected ${url}`)
  })
  show('finance', '/admin/reconciliation?run_id=run-1')
  await screen.findByText('缺少请求标识')
  fireEvent.click(screen.getByRole('button', { name: '复核' }))
  const dialog = await screen.findByRole('dialog')
  expect(dialog).toHaveTextContent('run-1')
  expect(dialog).toHaveTextContent('req_demo_c')
  fireEvent.change(screen.getByLabelText('复核结论'), { target: { value: 'no_adjustment' } })
  fireEvent.change(screen.getByLabelText('复核原因'), { target: { value: '核对导出后说明，不调整' } })
  fireEvent.click(screen.getByRole('button', { name: '核对并继续' }))
  expect(await screen.findByText('确认追加复核？')).toBeInTheDocument()
  expect(screen.getByText('已说明，不调整账务')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '确认提交复核' }))
  await screen.findByText('复核结论已追加，原差异与账务数据未修改。')
  const call = request.mock.calls.find(call => call[0] === '/api/admin/reconciliation/findings/finding-1/review')
  expect(call?.[1]).toEqual({ conclusion: 'no_adjustment', reason: '核对导出后说明，不调整' })
  expect(call?.length).toBe(2)
  expect(call?.[1]).not.toHaveProperty('operator')
})

it('review network failure reports uncertain result without automatic retry', async () => {
  let posts = 0
  request.mockImplementation(async (url, body) => {
    if (url === '/api/admin/reconciliation/findings/finding-1/review' && body) {
      posts += 1
      throw new Error('timeout')
    }
    if (url === '/api/admin/reconciliation/runs/run-1') return detail
    if (url.startsWith('/api/admin/reconciliation/runs?')) return runPage
    throw new Error(`unexpected ${url}`)
  })
  show('finance', '/admin/reconciliation?run_id=run-1')
  await screen.findByText('缺少请求标识')
  fireEvent.click(screen.getByRole('button', { name: '复核' }))
  await screen.findByRole('dialog')
  fireEvent.change(screen.getByLabelText('复核原因'), { target: { value: '核对后跟进' } })
  fireEvent.click(screen.getByRole('button', { name: '核对并继续' }))
  await screen.findByText('确认追加复核？')
  fireEvent.click(screen.getByRole('button', { name: '确认提交复核' }))
  await screen.findByText(/提交结果待核实/)
  expect(posts).toBe(1)
  expect(screen.getByRole('button', { name: '关闭并刷新批次' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '确认提交复核' })).not.toBeInTheDocument()
})

it('finance uploads manifest and pages only after preview and confirmation', async () => {
  request.mockImplementation(async (url, body) => {
    if (url === '/api/admin/reconciliation/upload' && body) {
      return { run_id: 'run-new', previous_run_id: null, status: 'completed', summary: { issues: {} }, exit_code: 0 }
    }
    if (url === '/api/admin/reconciliation/runs/run-new') return { ...detail, id: 'run-new', findings: [] }
    if (url.startsWith('/api/admin/reconciliation/runs?')) return emptyRuns
    throw new Error(`unexpected ${url}`)
  })
  show('finance')
  await screen.findByText('所选范围暂无对账批次')
  const manifestText = JSON.stringify({ date: '2026-12-17', scope: 'all', complete: true, total: 2, pages: ['page.json'] })
  const manifestFile = new File([manifestText], 'manifest.json', { type: 'application/json' })
  const manifestInput = screen.getByLabelText('选择 manifest.json')
  Object.defineProperty(manifestInput, 'files', { configurable: true, value: [manifestFile] })
  fireEvent.change(manifestInput)
  await screen.findByText('2026-12-17')
  expect(screen.getByText('是（true）')).toBeInTheDocument()
  expect(screen.getByText('0 / 1')).toBeInTheDocument()
  expect(screen.getByText('缺少分页文件：page.json')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '确认提交核对' })).toBeDisabled()

  const pageText = JSON.stringify({ state: 'OK', body: { data: [], total: 2 } })
  const pageFile = new File([pageText], 'page.json', { type: 'application/json' })
  const pagesInput = screen.getByLabelText('选择全部分页文件')
  Object.defineProperty(pagesInput, 'files', { configurable: true, value: [pageFile] })
  fireEvent.change(pagesInput)
  await waitFor(() => expect(screen.getByText('1 / 1')).toBeInTheDocument())
  expect(screen.queryByText(/缺少分页文件/)).not.toBeInTheDocument()
  expect(screen.queryByText(/state/)).not.toBeInTheDocument()
  const submit = screen.getByRole('button', { name: '确认提交核对' })
  expect(submit).toBeEnabled()
  fireEvent.click(submit)
  const dialog = await screen.findByRole('dialog')
  expect(dialog).toHaveTextContent('2026-12-17')
  expect(dialog).toHaveTextContent('2')
  fireEvent.click(screen.getByRole('button', { name: '确认上传并核对' }))
  await screen.findByText(/上传核对完成/)
  const calls = request.mock.calls.filter(call => call[0] === '/api/admin/reconciliation/upload')
  expect(calls.length).toBe(1)
  expect(calls[0][1]).toEqual({ date: '2026-12-17', manifest: manifestText, pages: { 'page.json': pageText } })
  expect(calls[0][2]).toEqual({ idempotencyKey: expect.any(String) })
})

it('denies customer before calling private endpoints', () => {
  setup()
  render(<MemoryRouter><Reconciliation user={makeUser('customer')} /></MemoryRouter>)
  expect(screen.getByText('无访问权限')).toBeVisible()
  expect(request).not.toHaveBeenCalled()
})

it('requires an explicit source check for each EF upload and never sends a client account', async () => {
  request.mockImplementation(async (url,body) => {
    if (url.endsWith('/upload') && body) return {run_id:'run-1',status:'completed',exit_code:0}
    return url.endsWith('/run-1') ? detail : emptyRuns
  })
  show('finance', '/admin/reconciliation', true)
  const manifest = JSON.stringify({date:'2026-12-17',scope:'all',complete:true,total:0,pages:['data.json']})
  const page = JSON.stringify({state:'OK',body:{data:[],total:0}})
  for (const [label,filename,text] of [['选择 manifest.json','manifest.json',manifest],['选择全部分页文件','data.json',page]]) {
    const input=screen.getByLabelText(label)
    Object.defineProperty(input,'files',{configurable:true,value:[new File([text],filename)]})
    fireEvent.change(input)
  }
  await screen.findByText('1 / 1')
  for (const cancel of [true,false]) {
    fireEvent.click(screen.getByText('确认提交核对'))
    const submit = await screen.findByRole('button',{name:'确认上传并核对'})
    expect(submit).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox',{name:/我已核实清单/}))
    expect(submit).toBeEnabled()
    if (cancel) {
      fireEvent.click(screen.getByText('返回修改'))
      await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull())
    } else fireEvent.click(submit)
  }
  await screen.findByText(/上传核对完成/)
  const writes=request.mock.calls.filter(([,body])=>body)
  expect(writes).toHaveLength(1)
  expect(writes[0][1]).toEqual({date:'2026-12-17',manifest,pages:{'data.json':page},source_confirmed:true})
})

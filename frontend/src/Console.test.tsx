import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ConfigProvider } from 'antd'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api, ApiError, type User } from './api'
import AccessPolicy from './AccessPolicy'
import Console from './Console'

vi.mock('./api', async original => ({ ...await original<typeof import('./api')>(), api: vi.fn() }))
const request = vi.mocked(api)
const customer = {id:crypto.randomUUID(), name:'甲方演示客户'}
const user: User = {role:'customer', id:'actor', username:'first', display_name:'', email:'', status:'active', permissions:[], customer_id:customer.id, customer_name:customer.name, last_login_at:null}
const summary = {name:customer.name, customer_id:customer.id, balance:'0.000000', reserved:'1.000000', available:'-1.000000', today:{requests:0,net_consumption:'0.000000'}, recent:[], model_count:0, self_service:false, active_keys:0, max_keys:null, rpm_limit:null, mock_enabled:false}
const page = {items:[],total:0,page:1,page_size:20}
const policy = {configured:false, revision:0, self_service:false, allowed_models:[], available_models:['model-a'], active_keys:0, keys:[]}
function show(route: string, role: User['role'] = 'customer') {
  const client = new QueryClient({defaultOptions:{queries:{retry:false}}})
  const actor = {...user, role}
  render(<ConfigProvider button={{autoInsertSpace:false}} theme={{token:{motion:false}}}>
    <QueryClientProvider client={client}><MemoryRouter initialEntries={[route]}>
      {route === '/policy' ? <AccessPolicy user={actor} customer={customer} /> : <Console user={actor} />}
    </MemoryRouter></QueryClientProvider>
  </ConfigProvider>)
  return client
}
beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {} }))
  const style = window.getComputedStyle.bind(window)
  vi.spyOn(window, 'getComputedStyle').mockImplementation(element => style(element))
  request.mockImplementation(async path => path.endsWith('overview') ? summary : page)
})
afterEach(() => {cleanup(); request.mockReset(); vi.unstubAllGlobals(); vi.restoreAllMocks()})

it('scopes private queries to both identities and aborts pending reads when leaving', async () => {
  request.mockImplementation(() => new Promise(() => {}))
  const client = show('/console')
  expect(screen.getByRole('status')).toHaveTextContent('正在加载')
  expect(client.getQueryCache().getAll()[0].queryKey).toEqual(['console',user.id,customer.id,'overview'])
  const signal = request.mock.calls[0][2]?.signal
  cleanup()
  expect(signal?.aborted).toBe(true)
})
it('keeps negative available balances visible and separates onboarding steps', async () => {
  show('/console')
  expect(await screen.findByText('-1.000000')).toBeVisible()
  expect(screen.getByText(/暂无有效 Key/)).toBeVisible()
  expect(screen.getByText(/暂无模型/)).toBeVisible()
  expect(screen.getByText(/可用余额不足/)).toBeVisible()
  expect(request.mock.calls.every(([path]) => path.startsWith('/api/console/'))).toBe(true)
})
it('does not fetch mock orders in business mode', async () => {
  show('/console/orders')
  expect(await screen.findByText('在线充值暂未开放，请联系平台')).toBeVisible()
  expect(request).toHaveBeenCalledTimes(1)
  expect(screen.queryByLabelText('充值金额')).toBeNull()
})
it('checks exact decimal boundaries and retains idempotency across uncertain order creation', async () => {
  request.mockImplementation(async (path,body) => {
    if (body) throw new Error()
    return path.endsWith('overview') ? {...summary,mock_enabled:true} : page
  })
  show('/console/orders')
  const input = await screen.findByLabelText('充值金额')
  const button = screen.getByText('创建模拟订单').closest('button')!
  for (const value of ['0.99','1e3','1.000','50000.01','50001','-1','']) {
    fireEvent.change(input,{target:{value}}); expect(button).toBeDisabled()
  }
  for (const value of ['1','1.20','50000.00']) {
    fireEvent.change(input,{target:{value}}); expect(button).toBeEnabled()
  }
  fireEvent.click(button)
  await waitFor(() => expect(screen.getByText(`${customer.name} · 50000.00 元`)).toBeVisible())
  fireEvent.click(screen.getByText('确认下单'))
  await screen.findByText(/提交结果待核实/)
  fireEvent.click(screen.getByText('确认下单'))
  await waitFor(() => expect(request.mock.calls.filter(([,body]) => body)).toHaveLength(2))
  const writes = request.mock.calls.filter(([,body]) => body)
  expect(writes[0][1]).toEqual({amount:'50000.00', confirmed:true})
  expect(writes[0][2]?.idempotencyKey).toBeTruthy()
  expect(writes[1][2]?.idempotencyKey).toBe(writes[0][2]?.idempotencyKey)
})
it('renders a read-only Key list by default', async () => {
  show('/console/api-keys')
  expect(await screen.findByText(/由平台管理员管理/)).toBeVisible()
  expect(screen.queryByText('创建 Key')).toBeNull()
})
it.each([true,false])('never caches one-time credentials, replay=%s', async replayed => {
  request.mockImplementation(async (path,body) => {
    if (body) return {id:crypto.randomUUID(),plaintext:replayed ? null : '<API_KEY>',replayed}
    if (path.endsWith('overview')) return {...summary,self_service:true,max_keys:3,remaining_keys:3}
    if (path.endsWith('models')) return {items:[{id:'model-a',grantable:true},{id:'model-b',grantable:false}]}
    return page
  })
  const client = show('/console/api-keys')
  fireEvent.click(await screen.findByText('创建 Key'))
  fireEvent.change(screen.getByLabelText('Key 名称'),{target:{value:'测试'}})
  fireEvent.click(await screen.findByText('model-a'))
  expect(screen.queryByText('model-b')).toBeNull()
  fireEvent.click(screen.getByText('确认创建'))
  if (replayed) await screen.findByText(/无法再次获取明文/)
  else {
    await screen.findByTestId('issued-key')
    fireEvent.click(screen.getByText('我已安全保存')); fireEvent.click(screen.getByText('确认关闭'))
  }
  expect(screen.queryByTestId('issued-key')).toBeNull()
  expect(request.mock.calls.find(([,body]) => body)?.[1]).toEqual({name:'测试',allowed_models:['model-a']})
  expect(JSON.stringify(client.getQueriesData({}))).not.toContain('<API_KEY>')
  expect(client.getMutationCache().getAll()).toHaveLength(0)
})
it('does not guess an unconfigured gateway or make network calls on copy', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined)
  vi.stubGlobal('navigator',{clipboard:{writeText}})
  request.mockImplementation(async path => path.endsWith('guide') ? {base_url:null} : page)
  show('/console/guide')
  await screen.findByText(/网关地址尚未配置/)
  fireEvent.click(screen.getAllByText('复制示例')[2])
  await screen.findByText('已复制')
  expect(writeText.mock.calls[0][0]).toContain("'<BASE_URL>/chat/completions'")
  expect(writeText.mock.calls[0][0]).toContain('<API_KEY>')
  expect(request).toHaveBeenCalledTimes(2)
})
it('distinguishes catalogue failure from no models', async () => {
  request.mockRejectedValueOnce(new Error())
  show('/console/models')
  await screen.findByText('服务暂不可用')
  fireEvent.click(screen.getByText('重试'))
  expect(await screen.findByText(/暂无模型/)).toBeVisible()
})
it('keeps exact usage and unknown charges separate and validates date boundaries', async () => {
  request.mockImplementation(async path => path.includes('/usage') ? {...page,total:1,completed:1,items:[{id:'usage',model:'model-a',usage_source:'estimated',outcome:'completed',settlement:'pending',amount:'0.00038768',charged:null}]} : page)
  show('/console/usage')
  expect(await screen.findByText('0.00038768')).toBeVisible()
  expect(screen.getByText('待结算')).toBeVisible()
  expect(screen.getByText('估算')).toBeVisible()
  expect(screen.queryByText('0.000000')).toBeNull()
  fireEvent.change(screen.getByLabelText('开始日期'),{target:{value:'2025-01-01'}})
  fireEvent.change(screen.getByLabelText('结束日期'),{target:{value:'2025-04-01'}})
  fireEvent.click(screen.getByText('查询'))
  expect(await screen.findByText(/最多 90 天/)).toBeVisible()
})
it.each(['customer','finance'] as const)('never requests access policies for %s', role => {
  show('/policy',role)
  expect(request).not.toHaveBeenCalled()
})
it('restricts operators to viewing policy', async () => {
  request.mockResolvedValue(policy)
  show('/policy','operator')
  await screen.findByText(/未配置策略/)
  expect(screen.queryByText('编辑授权策略')).toBeNull()
})
it('blocks policy changes conflicting with wildcard, outside models, limits and count', async () => {
  request.mockResolvedValue({...policy,active_keys:4,keys:[{id:'1',name:'旧授权',allowed_models:['*'],rpm_limit:61,concurrency_limit:5},{id:'2',name:'历史授权',allowed_models:['model-b'],rpm_limit:60,concurrency_limit:5}]})
  show('/policy','super_admin')
  fireEvent.click(await screen.findByText('编辑授权策略'))
  fireEvent.click(screen.getByText('model-a'))
  fireEvent.change(screen.getByLabelText('变更原因'),{target:{value:'测试'}})
  await waitFor(() => expect(screen.getByText(/通配 1 · 超范围 1 · 单 Key 超限 1/)).toBeVisible())
  expect(screen.getByText('有效 Key 数量超限')).toBeVisible()
  expect(screen.getByText('预览变更').closest('button')).toBeDisabled()
})

it('explains missing fields and submits only after policy preview and confirmation', async () => {
  request.mockImplementation(async (_,body) => body ? {revision:1} : policy)
  show('/policy','super_admin')
  fireEvent.click(await screen.findByText('编辑授权策略'))
  await waitFor(() => expect(screen.getByText(/请先勾选至少一个授权模型、填写变更原因/)).toBeVisible())
  fireEvent.click(screen.getByText('model-a'))
  expect(screen.getByText('请先填写变更原因。')).toBeVisible()
  fireEvent.change(screen.getByLabelText('变更原因'),{target:{value:'复核'}})
  fireEvent.click(screen.getByText('预览变更'))
  expect(request.mock.calls.filter(([,body])=>body)).toHaveLength(0)
  fireEvent.click(screen.getByText('确认保存策略'))
  expect(await screen.findByText('策略已保存')).toBeVisible()
  expect(request.mock.calls.filter(([,body])=>body)).toHaveLength(1)
})
it('explains an unapproved exercise customer without suggesting a lost Key', async () => {
  request.mockImplementation(async (_,body) => {
    if (body) throw new ApiError(403,'forbidden')
    return policy
  })
  show('/policy','super_admin')
  fireEvent.click(await screen.findByText('编辑授权策略'))
  fireEvent.click(screen.getByText('model-a'))
  fireEvent.change(screen.getByLabelText('变更原因'),{target:{value:'复核'}})
  fireEvent.click(screen.getByText('预览变更'))
  fireEvent.click(screen.getByText('确认保存策略'))
  await waitFor(() => expect(screen.getByText(/无权保存该企业的策略/)).toBeVisible())
  expect(screen.queryByText(/明文无法找回/)).toBeNull()
})

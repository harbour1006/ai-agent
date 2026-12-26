import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ConfigProvider } from 'antd'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import App from './App'
import type {User} from './api'

const customer = crypto.randomUUID()
const policy = {configured:false, confirmed:false, self_service:false, revision:0, allowed_models:[], available_models:['test-model'], active_keys:0, keys:[]}
const submissions: Record<string,unknown>[] = []
const requests: string[] = []
function show(path:string, role:User['role'], self=false, funds=true, reports=false) {
  const actor = {id:'member', role, username:'登录人', customer_id:role==='customer' ? customer:null,
    tenant_id: self ? 'self':'a', customer_name:'甲方一企', permissions:['manage_users'],
    enterprise_open:true, business_open:self, directory_open:!self, funds_open:funds, reports_open:reports}
  const page = {items:[],total:0,page:1,page_size:20,mock_enabled:true}
  const customerView = {id:customer,name:'甲方一企',status:'active',balance:'10.000000',reserved:'0.000000',available:'10.000000',checked_at:'2026-12-26T00:00:00Z',created_at:'2026-12-01T00:00:00Z',mock_enabled:true}
  vi.stubGlobal('fetch', async (url:string,init:RequestInit)=>{
    requests.push(url)
    if (url==='/api/auth/me' || url==='/api/console/workspace') return Response.json(actor)
    if (url==='/api/platform/workspace') return Response.json({requests:2,tokens:174,total:3,active:3,disabled:0,balance:'99.199900',profit:'private'})
    if (url.startsWith('/api/platform/tenants?')) return Response.json(page)
    if (url==='/api/auth/csrf') return Response.json({csrf_token:crypto.randomUUID()})
    if (url.endsWith('/access-policy')) {
      if (init.body) { submissions.push(JSON.parse(String(init.body))); return Response.json({revision:1}) }
      return Response.json(policy)
    }
    if (url===`/api/admin/customers/${customer}` || url==='/api/console/balance') return Response.json(customerView)
    if (url.startsWith('/api/admin/funds') || url.startsWith('/api/admin/orders') || url.startsWith('/api/console/orders') || url.startsWith('/api/console/ledger')) return Response.json(page)
    if (url==='/api/console/key-summary') return Response.json({...policy,confirmed:true,active_keys:2,self_service:true,remaining_keys:1,max_keys:3,allowed_models:['test-model']})
    if (url.startsWith('/api/console/api-keys?')) return Response.json({...page,total:2,items:[true,false].map((ef_callable,i)=>({id:String(i),ef_callable,exercise_callable:!ef_callable,status:'active',name:`密钥${i}`,allowed_models:['test-model']}))})
    return Response.json({}, {status:403})
  })
  render(<ConfigProvider button={{autoInsertSpace:false}} theme={{token:{motion:false}}}>
    <QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={[path]}><App /></MemoryRouter></QueryClientProvider>
  </ConfigProvider>)
}
beforeEach(()=>{
  vi.stubGlobal('matchMedia',()=>({matches:false,addListener(){},removeListener(){}}))
  const style=window.getComputedStyle.bind(window)
  vi.spyOn(window,'getComputedStyle').mockImplementation(element=>style(element))
})
afterEach(()=>{cleanup();vi.restoreAllMocks();vi.unstubAllGlobals();requests.length=0;submissions.length=0})

it.each([
  ['/admin/funds','platform_admin',false,true], ['/admin/orders','customer',false,true], ['/admin/orders','super_admin',true,false],
  ['/admin/reports','super_admin',false,true], ['/admin/usage','finance',true,true], ['/console/exercise-account','customer',false,true],
  ['/console/usage','customer',false,true], ['/console/funds','customer',false,false],
] as const)('denies %s to %s outside its own capability',async (path,role,self,funds)=>{
  show(path,role,self,funds)
  await screen.findByText('无访问权限')
  expect(requests).toEqual(['/api/auth/me'])
})

it.each(['operator','finance','super_admin'] as const)('enables scoped accounts but not reports for %s',async role=>{
  show('/admin/funds',role)
  expect(await screen.findByText(/隔离演示环境/)).toBeVisible()
  expect(screen.getByRole('link',{name:/模拟订单$/})).toBeVisible()
  expect(screen.queryByRole('link',{name:/经营报表$/})).toBeNull()
  expect(requests.filter(path=>path.includes('overview'))).toEqual([])
})

it.each([['/console','10.000000'],['/console/funds','账户流水'],['/console/orders','创建模拟订单'],['/console/api-keys','企业消费用途']] as const)('uses the enterprise ledger, not the CD account: %s',async (path,label)=>{
  show(path,'customer')
  expect((await screen.findAllByText(label))[0]).toBeVisible()
  expect(screen.queryByText('测试账户')).toBeNull()
  expect(requests.filter(u=>/overview|exercise-account|usage/.test(u))).toEqual([])
  if (path.endsWith('api-keys')) {
    expect(screen.getByText('旧演练用途 · 不可调用')).toBeVisible()
    expect(screen.queryByText('本机测试用途')).toBeNull()
  }
})

it.each([[true,false],[false,true],[false,false]])('saves only confirmed balance=%s, topup=%s independently',async (balance,topup)=>{
  show('/admin/customers/'+customer,'super_admin')
  fireEvent.click(await screen.findByText('编辑授权策略'))
  const check=screen.getByLabelText('允许 Key 查询企业余额')
  const create=screen.getByLabelText('允许 Key 创建和查询模拟充值订单')
  expect(check).not.toBeChecked();expect(create).not.toBeChecked()
  if (balance) fireEvent.click(check)
  if (topup) fireEvent.click(create)
  fireEvent.click(screen.getByText('test-model'))
  fireEvent.change(screen.getByLabelText('变更原因'),{target:{value:'本机复核'}})
  fireEvent.click(screen.getByText('预览变更'))
  expect(submissions).toHaveLength(0)
  expect(screen.getByText(`Key 查询余额：关闭 → ${balance?'允许':'关闭'}`)).toBeInTheDocument()
  fireEvent.click(screen.getByText('确认保存策略'))
  await waitFor(()=>expect(submissions).toEqual([expect.objectContaining({allow_balance:balance,allow_topup:topup,confirmed:true})]))
  expect(requests.filter(u=>u.includes('usage'))).toEqual([])
})

it('keeps legacy self policy payload unchanged',async ()=>{
  show('/admin/customers/'+customer,'super_admin',true)
  fireEvent.click(await screen.findByText('编辑授权策略'))
  expect(screen.queryByLabelText('允许 Key 查询企业余额')).toBeNull()
  fireEvent.click(screen.getByText('test-model'))
  fireEvent.change(screen.getByLabelText('变更原因'),{target:{value:'复核'}})
  fireEvent.click(screen.getByText('预览变更'))
  fireEvent.click(screen.getByText('确认保存策略'))
  await waitFor(()=>expect(submissions).toHaveLength(1))
  expect(submissions[0]).not.toHaveProperty('allow_balance')
  expect(submissions[0]).not.toHaveProperty('allow_topup')
})

it('shows only authorized platform totals and no operational navigation',async()=>{
  show('/platform','platform_admin',false,false,true)
  expect(await screen.findByText('全平台已记录请求：2 · Token 总量：174')).toBeVisible()
  expect(screen.queryByText(/99.199900|private|资金管理|经营报表/)).toBeNull()
  expect(requests.every(path=>path.startsWith('/api/platform/') || path==='/api/auth/me')).toBe(true)
})
it.each(['super_admin','operator','finance'] as const)('opens EF analytics navigation without changing legacy business rights for %s',async(role)=>{
  show('/admin/funds',role,false,true,true)
  await screen.findByText(/隔离演示环境/)
  expect(screen.getByRole('link',{name:/经营报表$/})).toBeVisible()
  expect(screen.queryByRole('link',{name:/渠道管理$/})).toBeNull()
  expect(Boolean(screen.queryByRole('link',{name:/上游余额$/}))).toBe(role!=='operator')
  expect(Boolean(screen.queryByRole('link',{name:/审计查询$/}))).toBe(role!=='operator')
})
it('keeps EF purpose markers on the full console without using the test wallet',async()=>{
  show('/console/api-keys','customer',false,true,true)
  expect(await screen.findByText('企业消费用途')).toBeVisible()
  expect(screen.getByText('旧演练用途 · 不可调用')).toBeVisible()
  expect(screen.getByRole('link',{name:/用量与消费$/})).toBeVisible()
  expect(screen.queryByText('测试账户')).toBeNull()
  expect(requests.some(u=>u.includes('exercise-account'))).toBe(false)
})

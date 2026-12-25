// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ConfigProvider } from 'antd'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import App from './App'

const reads: string[] = []
const catalog = {
  revision:1, writable:true, channel:{name:'演练', enabled:true, ready:true, account:'内部账号'},
  models:[{id:'demo',name:'同名模型',published:true,default_max_tokens:2048,
    sale:['3','0.06','12'],cost:['2','0.04','8'],history:[{id:'private',kind:'cost',version:1,
    prices:['2','0.04','8'],created_at:'2026-12-18T00:00:00Z',reason:'内部原因'}]}],
}
function show(path:string,role:string,directory=true,business=false) {
  const account = {id:'actor',username:'测试账号',role,tenant_id:'tenant-a', customer_id:role==='customer'?'a1':null,
    enterprise_open:true,business_open:business,directory_open:directory,permissions:role==='super_admin'?['manage_users']:[]}
  const keys = [true,false].map((exercise_callable,i)=>({id:String(i), name:`示例${i}`, exercise_callable, allowed_models:['demo'], status:'active'}))
  vi.stubGlobal('fetch',async (url:string) => {
    reads.push(url)
    if (url === '/api/auth/me' || url === '/api/console/workspace') return Response.json(account)
    if (url === '/api/admin/catalog') return Response.json(catalog)
    if (url === '/api/console/key-summary') return Response.json({active_keys:2, max_keys:4,remaining_keys:2, self_service:true, confirmed:false,allowed_models:['demo']})
    if (url === '/api/console/exercise-account') return Response.json({balance:'9.999289', reserved:'0.000000',available:'9.999289',
      items:[{request_id:'req_test',model:'demo',charged_micro:711,outcome:'completed',cost:'内部成本',upstream_request_id:'内部请求'}]})
    if (url.startsWith('/api/console/api-keys?')) return Response.json({items:keys,total:2,page:1,page_size:20})
    if (url === '/api/console/models') return Response.json({items:catalog.models.map(m=>({...m,callable:true,grantable:true}))})
    return Response.json({}, {status:403})
  })
  render(<ConfigProvider button={{autoInsertSpace:false}} theme={{token:{motion:false}}}>
    <QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={[path]}><App /></MemoryRouter></QueryClientProvider>
  </ConfigProvider>)
}
beforeEach(()=>vi.stubGlobal('matchMedia', () => ({ matches:false, addListener() {}, removeListener() {} })))
afterEach(()=>{ cleanup(); vi.unstubAllGlobals(); reads.length=0 })

it.each([
  ['super_admin','/admin/channels',true,false], ['super_admin','/admin/funds',true,false],
  ['super_admin','/admin/models',false,false], ['platform_admin','/admin/models',true,false],
  ['customer','/console/orders',true,false], ['customer','/console/exercise-account',false,false],
  ['customer','/console/exercise-account',false,true], ['operator','/admin/procurement',true,false],
])('denies %s access to %s outside capability without loading data', async (role,path,directory,business)=>{
  show(path,role,directory,business)
  expect(await screen.findByText('无访问权限')).toBeVisible()
  expect(reads).toEqual(['/api/auth/me'])
})

it.each(['super_admin','operator','finance'])('limits pricing fields for %s and keeps procurement controls out of catalog', async role=>{
  show('/admin/prices',role)
  expect(await screen.findByText('0.06')).toBeVisible()
  expect(screen.queryByText(/内部账号|渠道管理|调整并发|经营报表|资金管理/)).toBeNull()
  expect(Boolean(screen.queryByText('内部原因'))).toBe(role!=='operator')
  expect(Boolean(screen.queryByText('调整价格'))).toBe(role==='super_admin')
  expect(reads).toEqual(['/api/auth/me','/api/admin/catalog'])
})

it('keeps exercise account separate from real funds and never renders extra internal fields',async()=>{
  show('/console/exercise-account','customer')
  expect(await screen.findByText('实扣 711 微元')).toBeVisible()
  expect(screen.getByText('测试余额：9.999289 元')).toBeVisible()
  expect(screen.queryByText(/内部成本|内部请求|资金流水|订单与充值/)).toBeNull()
  expect(reads).toEqual(['/api/auth/me','/api/console/workspace','/api/console/exercise-account'])
})

it('shows only the external sale price in enterprise model list',async()=>{
  show('/console/models','customer')
  expect(await screen.findByText('0.06')).toBeVisible()
  expect(screen.queryByText(/内部原因|内部账号|0\.04|成本/)).toBeNull()
  expect(reads.some(path=>path.includes('overview')||path.includes('/admin/'))).toBe(false)
})

it('does not auto-upgrade legacy rehearsal keys or issue before policy confirmation',async()=>{
  show('/console/api-keys','customer')
  expect(await screen.findByText('本机测试用途')).toBeVisible()
  expect(screen.getByText('旧演练用途 · 不可调用')).toBeVisible()
  expect(screen.getByText(/策略待复核/)).toBeVisible()
  expect(screen.queryByText('创建 Key')).toBeNull()
  expect(reads).not.toContain('/api/console/overview')
})

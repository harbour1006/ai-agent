// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ConfigProvider } from 'antd'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import App from './App'

const binding = {revision:3, approved:true, ceiling:32, capacity:16, enabled:false, bound:false, subscribed:false,
  ready:false, alias:'本租户演练账号', versions:[1,2], version:null, model:'本租户演练规格'}
const path = '/api/admin/procurement'
const permit = '/api/platform/tenants/north/procurement'
const tenant = {id:'north', name:'甲方', code:'tenant-a', status:'active',first_admin:'active', revision:8}
const csrf = crypto.randomUUID()
const writes: {url:string; data:Record<string,unknown>; headers:Record<string,string>}[] = []
const reads:string[] = []
function open(role:string, enabled=true, data:unknown=binding, platform=false, results=[200]) {
  vi.stubGlobal('fetch',async (url:string,options:RequestInit) => {
    if (options.method==='POST') {
      writes.push({url,data:JSON.parse(String(options.body)),headers:options.headers as Record<string,string>})
      return Response.json({ok:true,replayed:false},{status:results.shift() ?? 200})
    }
    reads.push(url)
    if (url==='/api/auth/me') return Response.json({id:'actor',username:'成员',role,tenant_id:role==='platform_admin'?null:'north',procurement_open:enabled, permissions:[]})
    if (url==='/api/auth/csrf') return Response.json({csrf_token:csrf})
    if (url==='/api/platform/workspace') return Response.json({total:1,active:1,disabled:0})
    if (url.startsWith('/api/platform/tenants?')) return Response.json({items:[tenant],total:1})
    if (url===path || url===permit) return Response.json(data)
    return Response.json({}, {status:403})
  })
  render(<ConfigProvider button={{autoInsertSpace:false}} theme={{token:{motion:false}}}>
    <QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={[platform ? '/platform':'/admin/procurement']}><App /></MemoryRouter></QueryClientProvider>
  </ConfigProvider>)
}
const click = (name:string) => fireEvent.click(screen.getByText(name,{selector:'button span'}))
function confirm(action:string) {
  fireEvent.change(screen.getByLabelText('变更原因'),{target:{value:'独立核验'}})
  fireEvent.click(screen.getByRole('checkbox'))
  click('确认'+action)
}

beforeEach(()=>{
  vi.stubGlobal('matchMedia', () => ({ matches:false, addListener() {}, removeListener() {} }))
  const style = window.getComputedStyle.bind(window)
  vi.spyOn(window,'getComputedStyle').mockImplementation(element=>style(element))
})
afterEach(()=>{
  cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); writes.length=0; reads.length=0
})

it.each(['operator','finance','customer','platform_admin','super_admin'])('does not request tenant procurement for %s without both capability and role', async role=>{
  open(role,role!=='super_admin')
  expect(await screen.findByText('无访问权限')).toBeVisible()
  expect(screen.queryByText('采购管理')).toBeNull()
  expect(reads).toEqual(['/api/auth/me'])
})

it('never loads or displays platform permits before capability approval',async()=>{
  open('platform_admin', false, binding, true)
  expect(await screen.findByText('甲方')).toBeVisible()
  expect(screen.queryByText('采购许可')).toBeNull()
  expect(reads).not.toContain(permit)
})

it('limits the platform to approval and capacity, even when the response includes tenant fields',async()=>{
  open('platform_admin',true,{...binding,enabled:true},true)
  fireEvent.click(await screen.findByText('采购许可'))
  expect(await screen.findByText('许可有效')).toBeVisible()
  expect(screen.queryByText(/本租户演练|绑定账号|登记订购/)).toBeNull()
  click('收紧上限')
  fireEvent.change(screen.getByLabelText(/新并发值/),{target:{value:'33'}})
  confirm('收紧上限')
  expect(await screen.findByText(/范围内且不同/)).toBeVisible()
  expect(writes).toHaveLength(0)
  fireEvent.change(screen.getByLabelText(/新并发值/),{target:{value:'12'}})
  click('确认收紧上限')
  await waitFor(()=>expect(writes).toHaveLength(1))
  expect(writes[0].url).toBe(permit)
  expect(writes[0].data).toEqual({revision:3,action:'ceiling',value:12,confirmed:true,reason:'独立核验'})
  expect(reads).not.toContain(path)
})

it('offers no binding or registration controls without a permit',async()=>{
  open('super_admin',true,{approved:false})
  expect(await screen.findByText(/当前没有可用的采购许可/)).toBeVisible()
  expect(screen.queryByText('绑定账号')).toBeNull()
  expect(reads).toEqual(['/api/auth/me',path])
})

it('never infers a binding or empty versions from a partial platform response',async()=>{
  open('super_admin',true,{approved:true,enabled:true,revision:12,ceiling:32})
  expect(await screen.findByText(/采购配置不完整/)).toBeVisible()
  expect(screen.queryByText('绑定账号')).toBeNull()
})

it('binds only an approved version with explicit confirmation and fresh CSRF, then refetches',async()=>{
  open('super_admin')
  fireEvent.click(await screen.findByText('绑定账号'))
  expect(screen.getByRole('button',{name:'登记订购'})).toBeDisabled()
  click('确认绑定账号')
  expect(await screen.findByText('请选择版本')).toBeVisible()
  expect(writes).toHaveLength(0)
  fireEvent.click(screen.getByLabelText('版本 1'))
  confirm('绑定账号')
  await waitFor(()=>expect(reads.filter(url=>url===path)).toHaveLength(2))
  expect(writes).toEqual([{url:path,data:{action:'bind',revision:3,value:1,reason:'独立核验',confirmed:true},headers:expect.objectContaining({'X-CSRF-Token':csrf,'Idempotency-Key':expect.any(String)})}])
  expect(reads).not.toContain('/api/admin/catalog')
})

it('freezes a rotation across network retry and requires reload on revision conflict',async()=>{
  open('super_admin',true,{...binding,bound:true,version:1},false,[503,409])
  fireEvent.click(await screen.findByText('轮换凭据'))
  expect(screen.queryByLabelText('版本 1')).toBeNull()
  fireEvent.click(screen.getByLabelText('版本 2'))
  confirm('轮换凭据')
  fireEvent.click(await screen.findByText('重试原提交'))
  expect(await screen.findByText(/配置已变化/)).toBeVisible()
  expect(writes).toHaveLength(2)
  expect(writes[0]).toEqual(writes[1])
  expect(writes[0].data.action).toBe('rotate')
  expect(screen.queryByText('确认轮换凭据')).toBeNull()
  click('重新加载')
  await waitFor(()=>expect(reads.filter(url=>url===path)).toHaveLength(2))
})

it('posts subscription without credentials, upstream address or tenant overrides', async()=>{
  open('super_admin',true,{...binding,bound:true,version:2,unexpected:'内部信息'})
  fireEvent.click(await screen.findByText('登记订购'))
  expect(screen.queryByText(/内部信息/)).toBeNull()
  confirm('登记订购')
  await waitFor(()=>expect(writes).toHaveLength(1))
  expect(writes[0].data).toEqual({action:'subscribe',revision:3,reason:'独立核验',confirmed:true})
})

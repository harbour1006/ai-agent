import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ConfigProvider } from 'antd'
import { afterEach, expect, it, vi } from 'vitest'
import { api, ApiError, type User } from './api'
import Catalog, {type Directory} from './Catalog'
import { checkPrices } from './CatalogEditor'

vi.mock('./api', async original => ({ ...await original<typeof import('./api')>(), api: vi.fn() }))
const request = vi.mocked(api)
const data:Directory = {
  revision:7, writable:true, channel:{name:'演示渠道',enabled:true,ready:true,capacity:32,limit:40,account:'内部账号',upstream_model:'内部映射'},
  models:[{id:'demo', name:'演示', published:true, default_max_tokens:2048, sale:['2','0.04','8'], cost:['2','0.04','8'],
    explicit_keys:4,wildcard_keys:2,history:[{id:'old',kind:'cost',version:1,prices:['1','0','4'],created_at:'2026-12-18T00:00:00Z',reason:'内部记录'}]}],
}
function show(view:'prices'|'models'|'channels', role:User['role']='super_admin', directory=data) {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {} }))
  const style = window.getComputedStyle.bind(window)
  vi.spyOn(window, 'getComputedStyle').mockImplementation(element => style(element))
  request.mockResolvedValue(directory)
  const client = new QueryClient({defaultOptions:{queries:{retry:false}}})
  const user:User={role,id:'actor',username:'test',email:'',display_name:'',customer_id:null,customer_name:null,last_login_at:null,permissions:[],status:'active'}
  render(<ConfigProvider button={{autoInsertSpace:false}} theme={{token:{motion:false}}}>
    <QueryClientProvider client={client}><Catalog user={user} view={view} label="目录" /></QueryClientProvider>
  </ConfigProvider>)
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); request.mockReset() })
const click = (text:string) => fireEvent.click(screen.getByText(text))
const fill = (label:string|RegExp,value:string) => fireEvent.change(screen.getByLabelText(label),{target:{value}})

it('rejects invalid precision, margins, cache price and range with exact decimal comparisons',()=>{
  for (const p of ['-1','0','1.005','NaN','Infinity','1e3','1000000','']) expect(checkPrices([p,'0.01','1'],['0','0','0'])).toBeTruthy()
  expect(checkPrices(['1','1.01','1'],['0','0','0'])).toContain('缓存')
  expect(checkPrices(['1','1','1'],['0','1','0'])).toContain('缓存')
  expect(checkPrices(['1','0.09','1'],['1','0.1','1'])).toContain('低于')
  expect(checkPrices(['999999.99','0.01','10'],['9','0','10.00'])).toBeUndefined()
})

it('operator sees neither cost history nor controls even with unexpected fields', async()=>{
  show('prices','operator')
  await screen.findByText('售价')
  expect(screen.queryByText(/成本|内部记录|调整价格|恢复此版/)).not.toBeInTheDocument()
})

it('read-only fallback has no create controls; model search handles no matches',async()=>{
  show('models','super_admin',{...data,writable:false})
  await screen.findByText('演示')
  expect(screen.queryByText('新建模型')).toBeNull()
  fill('搜索模型','missing')
  await screen.findByText('没有符合条件的模型')
})

it('requires reason and preview, freezes revision, retries once with the same idempotency key and handles conflict',async()=>{
  show('models')
  await screen.findByText('下架')
  click('下架')
  await screen.findByText(/显式授权 4 个 Key，通配授权 2 个 Key/)
  click('预览变更')
  await screen.findByText('请填写变更原因。')
  fill('变更原因','复核')
  click('预览变更')
  expect(request).toHaveBeenCalledTimes(1)
  request.mockRejectedValueOnce(new Error()).mockRejectedValueOnce(new ApiError(409,'catalog_conflict'))
  click('确认提交')
  await screen.findByText(/提交结果未确认/)
  click('确认提交')
  await screen.findByText(/配置冲突/)
  expect(request.mock.calls[1]).toEqual(['/api/admin/catalog',{revision:7,id:'demo',reason:'复核',action:'unpublish',confirmed:true},{idempotencyKey:expect.any(String)}])
  expect(request.mock.calls[2]).toEqual(request.mock.calls[1])
  expect(screen.queryByText('确认提交')).toBeNull()
  click('重新加载')
  await waitFor(()=>expect(request).toHaveBeenCalledTimes(4))
})

it('only submits an immutable historical version reference for restore',async()=>{
  show('prices')
  await screen.findByText('恢复此版')
  click('恢复此版')
  fill('变更原因','回退')
  click('预览变更')
  await screen.findByText(/成本：2 \/ 0.04 \/ 8 → 1 \/ 0 \/ 4/)
  click('确认提交')
  expect(request.mock.calls[1][1]).toEqual({action:'restore',version_id:'old',id:'demo',revision:7,reason:'回退',confirmed:true})
  await screen.findByText('恢复历史价格成功。')
})

it('creates only a draft with string prices and immutable server mapping',async()=>{
  show('models')
  await screen.findByText('新建模型')
  click('新建模型')
  fill(/对外 ID/,'DEMO')
  fill('变更原因','测试')
  click('预览变更')
  await screen.findByText(/对外 ID 重复/)
  fill(/对外 ID/,'demo-2')
  fill('展示名称','演示二')
  fill(/默认输出上限/,'2048')
  for (const kind of ['售价','成本']) {
    fill(`${kind} · 输入`,'2')
    fill(`${kind} · 缓存`,'0.04')
    fill(`${kind} · 输出`,'8')
  }
  click('预览变更')
  await screen.findByText(/存在零毛利项/)
  click('确认提交')
  expect(request.mock.calls[1][1]).toEqual({action:'create',name:'演示二',id:'demo-2',default_max_tokens:2048,
    sale:['2','0.04','8'],cost:['2','0.04','8'],revision:7,reason:'测试',confirmed:true})
  await screen.findByText('新建模型成功。')
})

it('blocks capacity above server limit',async()=>{
  show('channels')
  await screen.findByText('调整并发')
  click('调整并发')
  fill(/共享并发/,'41')
  fill('变更原因','调整')
  click('预览变更')
  await screen.findByText(/不能超过服务器上限/)
  expect(request).toHaveBeenCalledTimes(1)
})

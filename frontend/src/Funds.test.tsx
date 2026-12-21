import '@testing-library/jest-dom/vitest'
import {cleanup,fireEvent,render,screen} from '@testing-library/react'
import {MemoryRouter} from 'react-router-dom'
import {QueryClient,QueryClientProvider} from '@tanstack/react-query'
import {ConfigProvider} from 'antd'
import {afterEach,expect,it,vi} from 'vitest'
import {api,ApiError,type User} from './api'
import Funds from './Funds'
import {Adjustment,positive,type Account} from './Adjustment'

vi.mock('./api',async original=>({...await original<typeof import('./api')>(),api:vi.fn()}))
const request=vi.mocked(api)
const account:Account={customer_id:'demo',name:'演示',status:'active',balance:'10.000000',reserved:'3.000000',available:'7.000000',checked_at:'2026-12-17T17:00:00Z',consistent:true,mock_enabled:false}
function setup() {
  vi.stubGlobal('matchMedia',()=>({matches:false,addListener(){},removeListener(){}}))
  const style=window.getComputedStyle.bind(window)
  vi.spyOn(window,'getComputedStyle').mockImplementation(element=>style(element))
}
afterEach(()=>{cleanup();vi.restoreAllMocks();vi.unstubAllGlobals();request.mockReset()})
function show(role:User['role'],orders=false,row=account) {
  setup()
  request.mockImplementation(async url=>url.endsWith('/funds/demo') ? row : ({items:[],total:0,page:1,page_size:20,mock_enabled:false}))
  const user:User={id:'actor',role,username:'test',email:'',display_name:'',customer_id:null,customer_name:null,last_login_at:null,permissions:[],status:'active'}
  render(<MemoryRouter initialEntries={['/admin/funds?customer_id=demo']}><QueryClientProvider client={new QueryClient()}>
    <Funds user={user} orders={orders}/>
  </QueryClientProvider></MemoryRouter>)
}
it('uses integer microyuan through the signed 64-bit bound',()=>{
  for (const n of ['1','0.000001','10.000000','9223372036854.775807']) expect(positive(n)).toBe(true)
  for (const n of ['','0','0.000000','0.1234567','+1','-1',' 1','Infinity','NaN','1e3','9223372036854.775808','9'.repeat(200)]) expect(positive(n)).toBe(false)
})
it('does not call disabled payment endpoints',async()=>{
  show('finance',true)
  await screen.findByText('模拟支付未启用')
  expect(request.mock.calls.map(c=>c[0])).toEqual(['/api/admin/funds?page=1&page_size=1'])
})
it('denies customers before requesting private resources',()=>{
  show('customer')
  expect(request).not.toHaveBeenCalled()
})
it('does not allow operators to adjust',async()=>{
  show('operator')
  await screen.findByText('10.000000')
  expect(screen.queryByText('人工扣减',{selector:'button *'})).toBeNull()
})
it('locks writes on missing balances rather than showing zero',async()=>{
  show('finance',false,{...account,balance:null,reserved:null,available:null,consistent:false})
  await screen.findByText(/资金账户缺失/)
  expect(screen.queryByText('0.000000')).toBeNull()
  expect(screen.queryByRole('button',{name:'人工入账'})).toBeNull()
})
it('locks writes on inconsistent balances',async()=>{
  show('finance',false,{...account,consistent:false})
  await screen.findByText(/账实存在差异/)
  expect(screen.queryByRole('button',{name:'人工入账'})).toBeNull()
})
it('requires explicit risk confirmation and discards expired previews without retry',async()=>{
  setup()
  const success=vi.fn()
  request.mockResolvedValueOnce({...account,delta:'-8.000000',balance_after:'2.000000',available_after:'-1.000000',negative:true,preview_token:crypto.randomUUID()})
    .mockRejectedValueOnce(new ApiError(409,'conflict'))
  render(<ConfigProvider theme={{token:{motion:false}}}><Adjustment target={{action:'debit'}} account={account} close={vi.fn()} success={success}/></ConfigProvider>)
  fireEvent.change(screen.getByLabelText('金额（元）'),{target:{value:'8'}})
  fireEvent.change(screen.getByLabelText('操作原因'),{target:{value:'  核对  '}})
  fireEvent.click(screen.getByText('预览变动'))
  await screen.findByText('-1.000000')
  expect(request.mock.calls[0][1]).toEqual({customer_id:'demo',amount:'8',reason:'核对',action:'debit'})
  expect(screen.getByRole('button',{name:'确认记账'})).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(screen.getByText('确认记账'))
  await screen.findByText(/预览已过期/)
  expect(screen.queryByText('确认记账')).toBeNull()
  expect(request).toHaveBeenCalledTimes(2)
  expect(request.mock.calls[1][1]).toMatchObject({confirmed:true,risk_confirmed:true})
  expect(success).not.toHaveBeenCalled()
})

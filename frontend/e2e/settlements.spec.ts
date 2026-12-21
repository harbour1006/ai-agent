import { expect, test, type Page } from '@playwright/test'
import { execFileSync } from 'node:child_process'

import { backend as base } from './local'
const model='deepseek-v4.1-flash'
async function shot(page:Page,name:string) {
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true)
  if(process.env.PREVIEW_DIR) await page.screenshot({path:`${process.env.PREVIEW_DIR}/8d-${name}.png`,animations:'disabled',
    fullPage:!name.includes('risk'),mask:[page.locator('header > div:has(.ant-avatar)')],maskColor:'#e4eaf5'})
}
async function setup(page:Page,name:string) {
  await page.goto('/login')
  await page.getByLabel('用户名或邮箱').fill('admin')
  await page.locator('input[type=password]').fill(process.env.E2E_PASS!)
  await page.getByRole('button',{name:'登录'}).click()
  await page.locator('nav').getByText('客户管理').click()
  await page.getByRole('button',{name:/新建客户/}).click()
  await page.getByPlaceholder('请输入企业或个人名称').fill(name)
  await page.getByText('确认创建').click()
  await expect(page.getByRole('heading',{name})).toBeVisible()
  const detail=page.url()
  await page.getByText('签发 Key',{exact:true}).click()
  await page.getByPlaceholder('例如：生产环境').fill('资金验收')
  await page.getByRole('combobox',{name:/允许模型/}).press('ArrowDown')
  await page.getByRole('option',{name:model}).click()
  await page.keyboard.press('Escape')
  await page.getByText('确认签发').click()
  const key=await page.getByTestId('issued-key').innerText()
  await page.getByText('我已安全保存').click()
  await page.getByText('确认关闭').click()
  await page.goto(detail)
  await page.getByText('查看资金账户').click()
  await balance(page,'0.000000')
  const headers={Authorization:`Bearer ${key}`,'Content-Type':'application/json'}
  const chat=async(body:string,signal?:AbortSignal)=>{
    const response=await fetch(`${base}/v1/chat/completions`,{method:'POST',headers,body,signal})
    await response.text()
    return response.status
  }
  return {headers,chat,cid:detail.split('/').pop()!,wallet:page.url()}
}
async function balance(page:Page,value:string,frozen='0.000000',available=value) {
  await expect(page.locator('main dd')).toHaveText([value,frozen,available])
}
async function preview(page:Page,label:string,amount?:string) {
  if(amount) await page.getByRole('button',{name:label,exact:true}).click()
  else await page.getByRole('article').filter({hasText:label}).getByRole('button',{name:'全额冲正'}).click()
  const dialog=page.getByRole('dialog')
  if(amount) await dialog.getByLabel('金额（元）').fill(amount)
  await dialog.getByLabel('操作原因').fill('模拟环境验收')
  await dialog.getByRole('button',{name:'预览变动'}).press('Enter')
  await expect(dialog.getByText('确认记账')).toBeVisible()
  return dialog
}
async function confirm(page:Page) {
  await page.getByRole('button',{name:'确认记账'}).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByText('记账成功')).toBeVisible()
}
function repeat(order:string) {
  execFileSync('uv',['run','python','-m','tests.portal_server','redeliver',order],{cwd:'..',stdio:'ignore'})
}

test('资金闭环：丢失回执核实、人工扣减冲正、消费、模拟充值及重复通知',async({page})=>{
  const {chat,headers,wallet,cid}=await setup(page,'资金流程演示')
  const me=await (await page.request.get('/api/auth/me')).json()
  const commits:string[]=[]
  await page.route('**/api/admin/funds/commit',async route=>{
    commits.push(route.request().headers()['idempotency-key'])
    if(commits.length!==1) return route.continue()
    const response=await route.fetch()
    expect(response.status()).toBe(200)
    await route.abort()
  })
  const dialog=await preview(page,'人工入账','10.000000')
  await balance(page,'0.000000')
  await dialog.getByRole('button',{name:'确认记账'}).dblclick()
  await expect(dialog.getByText(/结果待核实/)).toBeVisible()
  await dialog.getByRole('button',{name:'按原标识核实',exact:true}).click()
  await expect(page.getByText(/已核实原记账结果/)).toBeVisible()
  expect(commits.length).toBe(2)
  expect(!!commits[0] && commits[0]===commits[1]).toBeTruthy()
  await balance(page,'10.000000')
  await expect(page.getByRole('article')).toHaveCount(1)
  await expect(page.getByRole('article')).toContainText(me.id)
  await preview(page,'人工扣减','2.500001')
  await confirm(page)
  await balance(page,'7.499999')
  await preview(page,'人工扣减')
  await confirm(page)
  await balance(page,'10.000000')
  await expect(page.getByRole('article').filter({hasText:'人工扣减'}).getByText('全额冲正')).toHaveCount(0)
  expect(await chat(JSON.stringify({model,messages:[{role:'user',content:'hi'}]}))).toBe(200)
  await page.reload()
  await balance(page,'9.999526')
  const topup=await fetch(`${base}/v1/topups`,{method:'POST',headers,body:JSON.stringify({amount:'1.23'})})
  expect(topup.status).toBe(200)
  const {order_id:order,payment_url}=await topup.json()
  const pay=await fetch(`${base}/mock/checkout/${order}/pay`,{method:'POST',headers:{'X-Checkout-Token':new URL(payment_url).hash.slice(1)}})
  expect(pay.status).toBe(200)
  repeat(order)
  await page.reload()
  await balance(page,'11.229526')
  await expect(page.getByRole('article').filter({hasText:'+1.230000'})).toHaveCount(1)
  await shot(page,'funds')
  await page.getByRole('link',{name:order}).click()
  await expect(page.getByRole('article').filter({hasText:'重复通知'})).toBeVisible()
  await page.getByText(/充值流水/).getByRole('link').click()
  await preview(page,'充值入账')
  await confirm(page)
  await balance(page,'9.999526')
  repeat(order)
  await page.goto(`/admin/orders?order_id=${order}`)
  await expect(page.getByText('已支付',{exact:true})).toBeVisible()
  await expect(page.getByText('入账已冲正')).toBeVisible()
  await expect(page.getByRole('article').filter({hasText:'重复通知'})).toHaveCount(2)
  await shot(page,'order')
  await page.setViewportSize({width:390,height:844})
  await shot(page,'order-mobile')
  await page.goto(wallet)
  await balance(page,'9.999526')
  await expect(page.getByRole('article')).toHaveCount(6)
  const ledger=await (await page.request.get(`/api/admin/ledger?customer_id=${cid}`)).json()
  expect(ledger.items.map((e:{amount:string;balance_after:string})=>[e.amount,e.balance_after])).toEqual([
    ['-1.230000','9.999526'],['1.230000','11.229526'],['-0.000474','9.999526'],['2.500001','10.000000'],['-2.500001','7.499999'],['10.000000','10.000000'],
  ])
  await shot(page,'funds-mobile')
})

test('在途冻结与两种负数确认、零扣费解冻和会话失效',async({page})=>{
  const {chat,cid}=await setup(page,'冻结演示')
  await preview(page,'人工入账','10')
  await confirm(page)
  await balance(page,'10.000000')
  // Input is 120 ASCII characters × 2; output cap 374970 × 8 = 3000000 microyuan in total.
  const body=JSON.stringify({model,messages:[{role:'user',content:'hi'}],max_tokens:374970}).padEnd(120)
  const controller=new AbortController()
  const inflight=chat(body,controller.signal).catch(()=>null)
  const reserved=async()=> (await (await page.request.get(`/api/admin/funds/${cid}`)).json()).reserved
  try {
    await expect.poll(reserved).toBe('3.000000')
    await page.reload()
    await balance(page,'10.000000','3.000000','7.000000')
    await page.getByRole('tab',{name:'冻结记录'}).click()
    await expect(page.getByRole('article').getByText('冻结中',{exact:true})).toBeVisible()
    const dialog=await preview(page,'人工扣减','8')
    await expect(dialog.getByText('-1.000000')).toBeVisible()
    await expect(dialog.getByRole('button',{name:'确认记账'})).toBeDisabled()
    await shot(page,'risk')
    await dialog.getByRole('checkbox').check()
    await confirm(page)
    await balance(page,'2.000000','3.000000','-1.000000')
    expect(await chat(JSON.stringify({model,messages:[{role:'user',content:'hi'}]}))).toBe(402)
  } finally { controller.abort(); await inflight }
  await expect.poll(reserved).toBe('0.000000')
  await page.reload()
  await balance(page,'2.000000')
  const risk=await preview(page,'人工扣减','3')
  await expect(risk.getByRole('button',{name:'确认记账'})).toBeDisabled()
  await risk.getByRole('checkbox').check()
  await confirm(page)
  await balance(page,'-1.000000')
  await preview(page,'人工入账','1')
  await page.context().clearCookies()
  await page.getByRole('button',{name:'确认记账'}).click()
  await expect(page.getByText('欢迎登录')).toBeVisible()
  await expect(page.getByText('模拟环境验收')).toHaveCount(0)
})

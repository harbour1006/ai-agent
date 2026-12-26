import { randomBytes } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { expect, test, type Page } from '@playwright/test'
import { enterSite, reconcileConsumption, staff } from './stage8h'
import { backend } from './local'
import { invite, issue, login, model, picture, publish, purchase } from './tenant-helpers'

const integrated = process.env.PORTAL_EXERCISE === '8h'

async function get(page: Page, path: string) {
  const response = await page.request.get('/api/' + path)
  expect(response.status()).toBe(200)
  return response.json()
}

async function activate(page: Page, admin: Page, employee: string) {
  const { link } = await invite(admin, employee)
  const password = randomBytes(20).toString('hex')
  await page.goto(link)
  await page.getByPlaceholder('12～128 个字符').fill(password)
  await page.getByPlaceholder('请再次输入新密码').fill(password)
  await page.getByRole('button', {name:'激活账号'}).click()
  await expect(page.getByText('欢迎登录')).toBeVisible()
  await login(page, employee, password)
  await expect(page.locator('nav').getByText('测试账户')).toHaveCount(0)
  return (await get(page, 'auth/me')).customer_id as string
}

async function configure(page:Page, side:'a'|'b') {
  await login(page, `exercise-${side}`, process.env.E2E_PASS, /^运营首页$/)
  await page.goto('/admin/procurement')
  await purchase(page, '绑定账号', 1)
  await purchase(page, '登记订购')
  await purchase(page, '启用渠道')
  await publish(page, side === 'a' ? ['3.00','0.06','12.00'] : ['4.00','0.08','16.00'])
  await page.goto('/admin/customers')
  await page.getByRole('link',{name:side==='a'?'甲方一企':'乙方一企'}).click()
  await page.getByText('编辑授权策略',{exact:true}).click()
  const dialog=page.getByRole('dialog')
  await dialog.getByText(/允许同一客户/).click()
  await dialog.getByText(model,{exact:true}).click()
  await expect(dialog.getByLabel('允许 Key 查询企业余额')).not.toBeChecked()
  await expect(dialog.getByLabel('允许 Key 创建和查询模拟充值订单')).not.toBeChecked()
  if (side === 'a') await dialog.getByLabel('允许 Key 查询企业余额').check()
  await dialog.getByLabel('变更原因').fill('企业消费及独立余额权限验收')
  await dialog.getByRole('button',{name:'预览变更'}).press('Enter')
  await expect(dialog.getByText('Key 模拟充值订单：关闭 → 关闭')).toBeVisible()
  await dialog.getByRole('button',{name:'确认保存策略'}).press('Enter')
  await expect(page.getByText(/企业策略已复核/)).toBeVisible()
}

async function keyFor(page:Page, balance:boolean) {
  await page.goto('/console/api-keys')
  const key = await issue(page)
  await expect(page.getByText('企业消费用途')).toBeVisible()
  const headers = {Authorization:`Bearer ${key}`,'Content-Type':'application/json'}
  const result=await fetch(`${backend}/v1/balance`,{headers,redirect:'error'})
  expect(result.status).toBe(balance?200:403)
  await result.body?.cancel()
  const topup=await fetch(`${backend}/v1/topups`,{headers,method:'POST',redirect:'error',body:JSON.stringify({amount:'10'})})
  expect(topup.status).toBe(403)
  await topup.body?.cancel()
  if (integrated) {
    const models=await fetch(`${backend}/v1/models`,{headers,redirect:'error'})
    expect(models.status).toBe(200)
    expect((await models.json()).data).toMatchObject([{id:model}])
  }
  return async (status:number) => {
    const call=await fetch(`${backend}/v1/chat/completions`,{headers,method:'POST',redirect:'error',body:JSON.stringify({model,messages:[{role:'user',content:'test'}],max_tokens:50})})
    await call.text()
    expect(call.status).toBe(status)
    return call.headers.get('x-request-id')
  }
}

async function fund(page:Page) {
  await page.goto('/console/orders')
  await page.getByLabel('充值金额').fill('10')
  await page.getByText('创建模拟订单').click()
  await page.getByText('确认下单').click()
  await page.getByText('前往模拟收银台').click()
  await page.getByText('模拟支付成功').click()
  await expect(page.getByText('充值成功 · 已入账')).toBeVisible()
  await page.goto('/console/orders')
  await expect(page.getByText('已入账',{exact:true})).toBeVisible()
  const orders=await get(page,'console/orders')
  expect(orders.total).toBe(1)
  return orders.items[0].id as string
}

async function report(page:Page, net:string, profit:string) {
  await page.goto('/admin/reports')
  await expect(page.getByRole('heading',{name:'区间汇总'})).toBeVisible()
  await expect(page.getByText('净消费（元）',{exact:true}).locator('..').locator('strong')).toHaveText(net)
  await expect(page.getByText('估算毛利（元）',{exact:true}).locator('..').locator('strong')).toHaveText(profit)
}

async function upload(page:Page, date='2026-12-17', contents?:Buffer) {
  await page.goto('/admin/reconciliation')
  const manifest={date,scope:'all',complete:true,total:contents?1:2,pages:['page.json']}
  await page.getByLabel('选择 manifest.json').setInputFiles({name:'manifest.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(manifest))})
  await page.getByLabel('选择全部分页文件').setInputFiles({name:'page.json',mimeType:'application/json',buffer:contents??readFileSync('../tests/fixtures/upstream_detail/detail_2026-12-17.json')})
  await page.getByRole('button',{name:'确认提交核对',exact:true}).click()
  const dialog=page.getByRole('dialog')
  const submit=dialog.getByRole('button',{name:'确认上传并核对'})
  await expect(submit).toBeDisabled()
  await dialog.getByRole('checkbox',{name:/我已核实清单/}).check()
  await submit.click()
  await expect(page.getByText(/上传核对完成/)).toBeVisible()
  await expect(page.getByRole('heading',{name:'批次 '+date})).toBeVisible()
  const id=new URL(page.url()).searchParams.get('run_id')
  expect(id).toBeTruthy()
  return id
}

test(integrated?'8H 官网、五角色与同笔消费复核审计':'本机 EF 隔离收款、消费、报表、日账与冲正',async ({page:a,browser})=>{
  test.setTimeout(210000)
  const [b,platform,one,peer,two,other]=await Promise.all(Array.from({length:6},()=>browser.newPage()))
  const extra: Page[]=[]
  try {
    if (integrated) await enterSite(platform)
    await login(platform,'platform')
    const before=await get(platform,'platform/workspace')
    await configure(a,'a')
    await configure(b,'b')
    const cid=await activate(one,a,'alpha-one')
    await a.goto('/admin/customers/'+cid)
    expect(await activate(peer,a,'alpha-peer')).toBe(cid)
    await a.goto('/admin/customers')
    await a.getByRole('link',{name:'甲方二企'}).click()
    await activate(two,a,'alpha-two')
    const otherId=await activate(other,b,'beta-one')
    const callA=await keyFor(one,true)
    const callB=await keyFor(other,false)
    await callA(402)
    await callB(402)
    const first=await fund(one)
    expect((await get(peer,'console/balance')).balance).toBe('10.000000')
    for (const page of [two,other]) {
      expect((await get(page,'console/balance')).balance).toBe('0.000000')
      expect((await page.request.get('/api/console/orders/'+first)).status()).toBe(404)
    }
    expect((await b.request.get('/api/admin/orders/'+first)).status()).toBe(404)
    expect((await a.request.get('/api/admin/funds/'+otherId)).status()).toBe(404)
    expect((await b.request.get('/api/admin/funds/'+cid)).status()).toBe(404)
    await fund(two)
    await fund(other)
    expect((await get(a,'admin/reports/operations')).summary.net_consumption).toBe('0.000000')
    const rid=await callA(200)
    const bid=await callB(200)
    for (const [page,expected] of [[one,'9.999289'],[peer,'9.999289'],[two,'10.000000'],[other,'9.999052']] as const) {
      const account=await get(page,'console/balance')
      expect(account.balance).toBe(expected)
      expect(account.reserved).toBe('0.000000')
    }
    await one.goto('/console/usage')
    await expect(one.getByText('0.000711',{exact:true})).toBeVisible()
    await expect(one.locator('main').getByText(/采购账号|凭据版本|成本/)).toHaveCount(0)
    await picture(one,'ef-consumption')
    await report(a,'0.000711','0.00023700')
    await picture(a,'ef-report')
    await report(b,'0.000948','0.00047400')
    await platform.reload()
    await expect(platform.getByText(`全平台已记录请求：${before.requests+2} · Token 总量：${before.tokens+174}`)).toBeVisible()
    expect((await platform.request.get('/api/admin/funds')).status()).toBe(403)
    if (integrated) {
      const finance=await staff(browser,a,extra)
      await reconcileConsumption({a,b,one,finance,cid,first,rid,bid,get,upload})
    }
    await a.goto('/admin/funds?customer_id='+cid)
    await a.getByRole('article').filter({hasText:'消费'}).getByRole('button',{name:'全额冲正'}).click()
    const dialog=a.getByRole('dialog')
    await dialog.getByLabel('操作原因').fill('隔离验收，冲正本企业金额')
    await dialog.getByText('预览变动').click()
    await dialog.getByText('确认记账').click()
    await expect(a.getByText('记账成功')).toBeVisible()
    expect((await get(peer,'console/balance')).balance).toBe('10.000000')
    expect((await get(other,'console/balance')).balance).toBe('9.999052')
    await report(a,'0.000000','-0.00047400')
    if (integrated) {
      expect((await get(two,'console/balance')).balance).toBe('10.000000')
      await report(b,'0.000948','0.00047400')
      const after=await get(a,'admin/ledger?customer_id='+cid)
      expect(after.total).toBe(3)
      expect(after.items[0]).toMatchObject({entry_type:'reversal',amount:'0.000711',reverses_entry_id:after.items[1].id})
      expect(after.items[1]).toMatchObject({request_id:rid,reversed_by:after.items[0].id})
      await peer.goto('/console/api-keys')
      const row=peer.getByRole('article').filter({hasText:'核价演练'})
      await row.getByText('吊销',{exact:true}).click()
      await peer.getByRole('button',{name:'确认吊销'}).press('Enter')
      await expect(row.getByText('已吊销')).toBeVisible()
      await callA(401)
      expect((await get(a,'admin/usage')).total).toBe(1)
      return
    }
    const runA=await upload(a)
    expect((await b.request.get('/api/admin/reconciliation/runs/'+runA)).status()).toBe(404)
    const runB=await upload(b)
    expect(runB).not.toBe(runA)
    expect(await upload(a)).toBe(runA)
    expect((await get(peer,'console/balance')).balance).toBe('10.000000')
  } finally {
    await Promise.all([...extra,b,platform,one,peer,two,other].map(page=>page.close()))
  }
})

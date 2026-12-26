import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, type APIResponse, type Browser, type Page } from '@playwright/test'
import { activate, invite, login } from './accounts'

async function screens(page: Page, name: string) {
  for (const width of [1440,820,390]) {
    await page.setViewportSize({width,height:900})
    await page.evaluate(()=>document.fonts.ready)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
    if (name === 'operations') {
      const chart = page.getByRole('img', { name: /^每日/ })
      await expect(chart.locator('svg')).toBeVisible()
      // A clipped but stale desktop chart is not a usable mobile chart.
      await expect.poll(() => chart.evaluate(el => {
        const svg = el.querySelector('svg')
        return !!svg && el.clientWidth > 0 && svg.clientWidth === el.clientWidth
      })).toBe(true)
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
    }
    if (process.env.MT_SCREEN_DIR) await page.screenshot({
      path:join(process.env.MT_SCREEN_DIR,`${name}-${width}.png`),animations:'disabled',fullPage:true,
      mask:[page.locator('header .ant-avatar'),page.locator('td,small,code').filter({hasText:/[0-9a-f]{8}|req_/i})],
    })
  }
  await page.setViewportSize({width:1440,height:900})
}

export async function enterSite(page:Page) {
  const calls:string[]=[]
  const watch=(r:import('@playwright/test').Request)=>{if (/^\/(api|v1)\//.test(new URL(r.url()).pathname)) calls.push(r.method())}
  page.on('request',watch)
  for (const path of ['/','/pricing','/docs/api']) {
    await page.goto(path)
    await expect(page.locator('h1')).toBeVisible()
  }
  page.off('request',watch)
  expect(calls).toEqual([])
  await page.locator('header').getByRole('link',{name:'登录控制台'}).press('Enter')
  await expect(page).toHaveURL('/login')
  await screens(page,'login')
}

export async function staff(browser:Browser, a:Page, extra:Page[]) {
  const self=await browser.newPage()
  extra.push(self)
  await login(self,'admin',process.env.E2E_PASS!)
  await a.goto('/admin')
  const ops=await activate(browser,await invite(a,'ops8h','本机运营','运营管理员'),'ops8h')
  extra.push(ops)
  const finance=await activate(browser,await invite(a,'fin8h','本机财务','财务管理员'),'fin8h')
  extra.push(finance)
  expect((await ops.request.get('/api/admin/audit')).status()).toBe(403)
  expect((await finance.request.get('/api/admin/api-keys')).status()).toBe(403)
  const usage=await ops.request.get('/api/admin/usage')
  expect(usage.status()).toBe(200)
  expect(await usage.text()).not.toMatch(/cost_amount|upstream_request_id/)
  await screens(ops,'operations')
  return finance
}

type Flow = {
  a:Page; b:Page; one:Page; finance:Page; cid:string; first:string; rid:string|null; bid:string|null
  get:(page:Page,path:string)=>ReturnType<APIResponse['json']>
  upload:(page:Page,date:string,contents:Buffer)=>Promise<string|null>
}

export async function reconcileConsumption({a,b,one,finance,cid,first,rid,bid,get,upload}:Flow) {
  expect(rid).toMatch(/^req_[a-f0-9]+$/)
  expect(bid).not.toBe(rid)
  const ledger='admin/ledger?customer_id='+cid
  const entries=await get(finance,ledger)
  expect(entries.total).toBe(2)
  const order=await get(finance,'admin/orders/'+first)
  expect(order).toMatchObject({customer_id:cid,status:'paid',consistent:true,amount:'10.000000'})
  expect(entries.items).toContainEqual(expect.objectContaining({id:order.entry_id,order_id:first,amount:'10.000000'}))
  expect((await get(finance,'admin/payment-callbacks?order_id='+first)).items).toMatchObject([
    {order_id:first,verified:true,result:'credited'},
  ])
  expect((await get(finance,'admin/holds?request_id='+rid)).items).toMatchObject([
    {request_id:rid,customer_id:cid,status:'settled'},
  ])
  expect(entries.items).toContainEqual(expect.objectContaining({request_id:rid,amount:'-0.000711',balance_after:'9.999289'}))
  const record=async (page:Page,id:string|null)=>{
    const user=await get(page,'auth/me')
    expect(user.tenant_id).toMatch(/^[a-f0-9-]{36}$/)
    const facts=readFileSync(join(process.env.PORTAL_TEST_DIR!,user.tenant_id+'.jsonl'),'utf8').trim().split('\n')
    expect(facts).toHaveLength(1)
    const fact=JSON.parse(facts[0])
    const usage=await get(page,'admin/usage')
    expect(usage.total).toBe(1)
    expect(usage.items[0]).toMatchObject({request_id:id,upstream_request_id:fact.row.requestId,
      sent_model:fact.row.inferenceName,prompt_tokens:37,completion_tokens:50,cached_tokens:0,cost_amount:'0.00047400'})
    return fact
  }
  const {row,subject}=await record(a,rid)
  const other=await record(b,bid)
  expect(other.subject).not.toEqual(subject)
  expect(other.row.requestId).not.toEqual(row.requestId)
  const visible=await get(one,'console/usage')
  expect(visible.items).toMatchObject([{request_id:rid,amount:'0.00071100',charged:'0.000711'}])
  expect(JSON.stringify(visible)).not.toContain(row.requestId)
  await screens(one,'enterprise')
  await screens(a,'reports')
  const day=row.startTime.slice(0,10)
  const submit=(tokens:number)=>upload(finance,day,Buffer.from(JSON.stringify({state:'OK',body:{total:1,
    data:[{...row,completionTokens:tokens,totalTokens:37+tokens}]}})))
  const runs='admin/reconciliation/runs/'
  const clean=await submit(50)
  expect(await get(finance,runs+clean)).toMatchObject({summary:{paired_count:1,matched_count:1},findings:[]})
  expect(await submit(50)).toBe(clean)
  const changed=await submit(51)
  expect(changed).not.toBe(clean)
  const batch=await get(finance,runs+changed)
  expect(batch).toMatchObject({previous_run_id:clean,summary:{paired_count:1,matched_count:0},
    findings:[{type:'field_mismatch',request_id:rid,customer_id:cid,upstream_request_id:row.requestId,
      details:{fields:['completion_tokens']},reviews:[]}]})
  const finding=batch.findings[0]
  expect((await b.request.get('/api/'+runs+changed)).status()).toBe(404)
  const article=finance.getByRole('article').filter({hasText:rid!})
  await article.getByRole('button',{name:'复核',exact:true}).click()
  const dialog=finance.getByRole('dialog')
  const reason='本机模拟导出多一个输出 Token，不调整账务'
  await dialog.getByLabel('复核结论').selectOption('no_adjustment')
  await dialog.getByLabel('复核原因').fill(reason)
  await dialog.getByRole('button',{name:'核对并继续'}).click()
  await dialog.getByRole('button',{name:'确认提交复核'}).click()
  await expect(article.getByText(reason)).toBeVisible()
  const operator=(await get(finance,'auth/me')).id
  const reviewed=await get(finance,runs+changed)
  expect(reviewed.findings[0].reviews).toMatchObject([{operator,reason,source:'web',conclusion:'no_adjustment'}])
  await finance.goto('/admin/audit')
  await finance.getByLabel('动作').fill('reconcile.review')
  await finance.getByLabel('对象 ID').fill(finding.id)
  await finance.getByRole('button',{name:'查询'}).click()
  await expect(finance.getByRole('row').filter({hasText:'reconcile.review'})).toHaveCount(1)
  const query='admin/audit?action=reconcile.review&object_id='+finding.id
  expect((await get(finance,query)).items).toMatchObject([{id:reviewed.findings[0].review.id,operator,
    object_id:finding.id,action:'reconcile.review',result:'success',source:'web',details:{run_id:changed,reason,conclusion:'no_adjustment'}}])
  expect((await get(b,query)).items).toEqual([])
  expect((await get(finance,ledger)).items).toEqual(entries.items)
  expect((await get(one,'console/balance')).balance).toBe('9.999289')
  await screens(finance,'audit')
  await finance.getByRole('button',{name:'退出登录'}).click()
  await expect(finance).toHaveURL('/login')
  await finance.goBack()
  await expect(finance).toHaveURL('/login')
  await expect(finance.getByText(reason)).toHaveCount(0)
}

import { expect, test, type Browser, type Page } from '@playwright/test'
import { randomBytes, randomUUID } from 'node:crypto'
import { execFileSync } from 'node:child_process'
import { writeFileSync } from 'node:fs'
import { backend } from './local'

const model = 'deepseek-v4.1-flash'
const api = '/api/console/'
async function login(page: Page, user: string, password: string) {
  await page.getByLabel('用户名或邮箱').fill(user)
  await page.locator('input[type=password]').fill(password)
  await page.getByRole('button',{name:'登录'}).click()
  await expect(page.getByRole('heading',{name:user === 'admin' ? '运营首页' : '客户工作区'})).toBeVisible()
}
async function customer(page: Page, name: string) {
  await page.goto('/admin/customers')
  await page.getByRole('button',{name:/新建客户/}).click()
  await page.getByPlaceholder('请输入企业或个人名称').fill(name)
  await page.getByText('确认创建').click()
  await expect(page.getByRole('heading',{name})).toBeVisible()
  return page.url()
}
async function account(admin: Page, browser: Browser, detail: string, user: string) {
  await admin.goto(detail)
  await admin.getByText('邀请登录').click()
  await admin.getByPlaceholder('不含 @').fill(user)
  await admin.getByPlaceholder('用作登录账号，不会自动发信').fill(`${user}@example.org`)
  await admin.getByPlaceholder('账号持有人的姓名或称呼').fill(user)
  await admin.getByText('生成邀请链接').click()
  const link = await admin.getByRole('textbox',{name:'一次性链接',exact:true}).inputValue()
  await admin.getByText('完成',{exact:true}).click()
  const page = await browser.newPage()
  const password = randomBytes(20).toString('hex')
  await page.goto(link)
  await page.getByPlaceholder('12～128 个字符').fill(password)
  await page.getByPlaceholder('请再次输入新密码').fill(password)
  await page.getByRole('button',{name:'激活账号'}).click()
  await login(page,user,password)
  return {page, password}
}
async function shot(page: Page, name: string) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await expect(page.getByTestId('issued-key')).toHaveCount(0)
  if (!process.env.PREVIEW_DIR) return
  await page.screenshot({path:`${process.env.PREVIEW_DIR}/8f-${name}.png`,animations:'disabled',fullPage:name !== 'policy',
    mask:[page.locator('header > div:has(.ant-avatar)'), page.locator('article code')], maskColor:'#e4eaf5'})
}
async function post(page: Page, path: string, data: object) {
  const {csrf_token} = await (await page.request.get('/api/auth/csrf')).json()
  const response = await page.request.post(api+path, {data, headers:{'X-CSRF-Token':csrf_token, Origin:new URL(page.url()).origin, 'Idempotency-Key':randomUUID()}})
  return response.status()
}
async function get(page: Page, path: string) {
  const response = await page.request.get(api + path)
  expect(response.status()).toBe(200)
  return response.json()
}
async function issue(page: Page, name: string) {
  await page.goto('/console/api-keys')
  await page.getByText('创建 Key',{exact:true}).click()
  await page.getByLabel('Key 名称').fill(name)
  await page.getByRole('dialog').getByText(model,{exact:true}).click()
  await page.getByRole('button',{name:'确认创建'}).press('Enter')
  const key = await page.getByTestId('issued-key').innerText()
  await page.getByText('我已安全保存').click()
  await page.getByRole('button',{name:'确认关闭'}).press('Enter')
  await expect(page.getByTestId('issued-key')).toHaveCount(0)
  await page.reload()
  await expect(page.getByText(name,{exact:true})).toBeVisible()
  await expect(page.getByTestId('issued-key')).toHaveCount(0)
  return key
}
async function chat(key: string, signal?: AbortSignal) {
  const message = {model, messages:[{role:'user', content:'hi'}]}
  const body = signal ? JSON.stringify({...message, max_tokens:374970}).padEnd(120) : JSON.stringify(message)
  const response = await fetch(`${backend}/v1/chat/completions`, {method:'POST', headers:{Authorization:`Bearer ${key}`,'Content-Type':'application/json'},body,signal})
  await response.body?.cancel()
  return response.status
}
async function revoke(page: Page, name: string) {
  await page.goto('/console/api-keys')
  const row = page.getByRole('article').filter({hasText:name})
  await row.getByText('吊销',{exact:true}).click()
  await page.getByRole('button',{name:'确认吊销'}).press('Enter')
  await expect(row.getByText('已吊销')).toBeVisible()
}

test('双客户零余额、自助授权、模拟到账、总限额、下架与会话隔离',async ({page:admin,browser}) => {
  test.setTimeout(120000)
  await admin.goto('/login')
  expect((await admin.request.get(api+'overview')).status()).toBe(401)
  await login(admin,'admin',process.env.E2E_PASS!)
  expect((await admin.request.get(api+'overview')).status()).toBe(403)
  const first = await customer(admin,'甲方演示企业')
  const second = await customer(admin,'乙方演示企业')
  const {page:a} = await account(admin,browser,first,'member8fa')
  const {page:peer} = await account(admin,browser,first,'peer8fa')
  const {page:b,password} = await account(admin,browser,second,'member8fb')
  for (const page of [a,b]) {
    await expect(page.getByText('0.000000',{exact:true}).first()).toBeVisible()
    await expect(page.getByText('暂无有效 Key。请联系平台管理员签发。')).toBeVisible()
  }
  let release!: () => void
  const pending = new Promise<void>(resolve => { release = resolve })
  await a.route('**/api/console/guide', async route => {
    await pending
    await route.fulfill({status:503,json:{}})
  }, {times:1})
  await a.goto('/console/guide')
  await expect(a.getByText('正在加载…').first()).toBeVisible()
  release()
  await expect(a.getByText('服务暂不可用')).toBeVisible()
  await a.getByRole('button',{name:'重试'}).click()
  await expect(a.getByText(`${backend}/v1`,{exact:true})).toBeVisible()
  await a.goto('/console/api-keys')
  await expect(a.getByText(/由平台管理员管理/)).toBeVisible()
  await expect(a.getByText('创建 Key')).toHaveCount(0)
  const draft = {name:'拒绝签发', allowed_models:[model]}
  expect([403,409]).toContain(await post(a,'api-keys',draft))
  await admin.goto(first)
  await admin.getByText('编辑授权策略',{exact:true}).click()
  const dialog = admin.getByRole('dialog')
  await dialog.getByText(/允许同一客户/).click()
  await dialog.getByText(model,{exact:true}).click()
  for (const [name,value] of [['客户总 RPM','6'],['客户总并发','2'],['有效 Key 上限','2']]) await dialog.getByLabel(name).fill(value)
  await dialog.getByLabel('变更原因').fill('本机模拟验收')
  await dialog.getByRole('button',{name:'预览变更'}).press('Enter')
  await expect(dialog.getByText('客户总 RPM：未配置 → 6')).toBeVisible()
  await shot(admin,'policy')
  await dialog.getByRole('button',{name:'确认保存策略'}).press('Enter')
  await expect(admin.getByText(/自助管理已开启/)).toBeVisible()
  for (const data of [{allowed_models:['*']},{allowed_models:['demo-local']},{customer_id:second.split('/').pop()},{rpm_limit:600}]) {
    expect([400,403,409]).toContain(await post(a,'api-keys',{...draft,...data}))
  }
  const key1 = await issue(a,'甲方测试')
  const key2 = await issue(peer,'甲方集成')
  await expect(peer.getByText(/名额已满/)).toBeVisible()
  expect(await post(a,'api-keys',draft)).toBe(409)
  const keys = (await get(a,'api-keys')).items
  expect(keys.length).toBe(2)
  expect((await get(b,'api-keys')).total).toBe(0)
  expect(await post(b,`api-keys/${keys[0].id}/revoke`,{confirmed:true})).toBe(404)
  await a.goto('/console/models')
  await a.getByLabel('按 Key 筛选').selectOption(keys[0].id)
  await expect(a.getByText('此 Key 可调用')).toBeVisible()
  await a.getByLabel('按 Key 筛选').selectOption('')
  await expect(a.getByText('已有有效 Key 可调用')).toBeVisible()
  await shot(a,'models')
  await a.goto('/console/orders')
  await a.getByLabel('充值金额').fill('10')
  await a.getByText('创建模拟订单').click()
  await expect(a.getByRole('dialog').getByText('甲方演示企业 · 10 元')).toBeVisible()
  await a.getByText('确认下单').dblclick()
  await expect(a.getByText('前往模拟收银台')).toBeVisible()
  const orders = await get(a,'orders')
  expect(orders.total).toBe(1)
  const order = orders.items[0].id
  expect(await post(b,`orders/${order}/checkout`,{confirmed:true})).toBe(404)
  await a.getByText('前往模拟收银台').click()
  await a.getByText('模拟支付成功').click()
  await expect(a.getByText('充值成功 · 已入账')).toBeVisible()
  execFileSync('uv',['run','python','-m','tests.portal_server','redeliver',order],{cwd:'..',stdio:'ignore'})
  await a.goto('/console/orders')
  await expect(a.getByText('已入账',{exact:true})).toBeVisible()
  await shot(a,'orders')
  expect((await get(a,'balance')).balance).toBe('10.000000')
  expect((await get(b,'balance')).balance).toBe('0.000000')
  expect(await chat(key1)).toBe(200)
  for (const page of [a,peer]) {
    await page.goto('/console/usage')
    await expect(page.getByText('0.00047400',{exact:true})).toBeVisible()
    await expect(page.getByText('0.000474',{exact:true})).toBeVisible()
    await expect(page.getByText('37 / 0')).toBeVisible()
    await expect(page.getByText(/^50 \/ /)).toBeVisible()
    expect((await get(page,'balance')).balance).toBe('9.999526')
  }
  await a.getByRole('row').nth(1).getByRole('button').click()
  await a.getByText('按请求 ID 查看入账时间与流水').click()
  await expect(a.getByText(/消费 · 支出 -0.000474 元/)).toBeVisible()
  await shot(a,'funds')
  await a.goto('/console')
  await expect(a.getByText('0.00047400',{exact:true})).toBeVisible()
  await shot(a,'home')
  await a.setViewportSize({width:390,height:844})
  await shot(a,'home-mobile')
  await a.getByLabel('打开导航').click()
  await a.getByRole('dialog').getByText('用量与消费').click()
  await expect(a.getByText('0.00047400',{exact:true})).toBeVisible()
  await shot(a,'usage-mobile')
  for (const resource of ['usage','ledger','orders','api-keys']) {
    expect((await get(b,resource)).total).toBe(0)
    const {items} = await get(a,resource)
    expect((await b.request.get(api+resource+'/'+items[0].id)).status()).toBe(404)
  }
  await admin.goto(second)
  await admin.getByText('签发 Key',{exact:true}).click()
  await admin.getByPlaceholder('例如：生产环境').fill('乙方独立额度')
  await admin.getByRole('combobox',{name:/允许模型/}).press('ArrowDown')
  await admin.getByRole('option',{name:model}).click()
  await admin.keyboard.press('Escape')
  await admin.getByText('确认签发').click()
  const independent = await admin.getByTestId('issued-key').innerText()
  await admin.getByText('我已安全保存').click()
  await admin.getByText('确认关闭').click()
  for (const key of [key2,key1,key2,key1,key2]) expect(await chat(key)).toBe(200)
  expect(await chat(key1)).toBe(429)
  expect(await chat(independent)).toBe(402) // Independent admission, still zero balance.
  await revoke(peer,'甲方测试')
  expect(await chat(key1)).toBe(401)
  const key3 = await issue(peer,'甲方替换')
  expect(await chat(key3)).toBe(429)
  writeFileSync(`${process.env.PORTAL_TEST_DIR}/gateway_test.advance`, '', {flag:'wx'})
  const controller = new AbortController()
  const calls = [key2,key3].map(k => chat(k,controller.signal).catch(() => null))
  const reserved = async () => (await get(peer,'balance')).reserved
  try {
    await expect.poll(reserved).toBe('6.000000')
    expect(await chat(key2)).toBe(429)
    expect(await reserved()).toBe('6.000000')
  } finally { controller.abort(); await Promise.all(calls) }
  await expect.poll(reserved).toBe('0.000000')
  expect(await chat(key2)).toBe(200)
  await admin.goto('/admin/models')
  const row = admin.getByRole('article').filter({has:admin.locator('strong',{hasText:model})})
  await row.getByText('下架',{exact:true}).click()
  await dialog.getByLabel('变更原因').fill('本机验收下架')
  await dialog.getByText('预览变更').click()
  await dialog.getByText('确认提交').click()
  await expect(dialog).toHaveCount(0)
  expect(await chat(key2)).toBe(404)
  await peer.goto('/console/models')
  await expect(peer.getByText(/暂无模型/)).toBeVisible()
  await peer.goto('/console/usage')
  await expect(peer.getByText('0.00047400',{exact:true}).first()).toBeVisible()
  await peer.getByRole('button',{name:'退出登录'}).click()
  await login(peer,'member8fb',password)
  await peer.goBack()
  await expect(peer.getByText(/乙方演示企业/).first()).toBeVisible()
  await expect(peer.getByText(/甲方/)).toHaveCount(0)
  await peer.goto('/console/usage')
  await expect(peer.getByText('暂无匹配记录')).toBeVisible()
  await expect(peer.getByText(/甲方/)).toHaveCount(0)
  await admin.goto(first)
  await admin.getByText('停用客户').click()
  await admin.getByText('确认停用').click()
  await expect(admin.getByText('启用客户')).toBeVisible()
  await a.getByText('刷新',{exact:true}).click()
  await expect(a.getByText('欢迎登录')).toBeVisible()
  expect(await chat(key2)).toBe(401)
  await admin.getByText('启用客户').click()
  await admin.getByText('确认启用').click()
  await expect(admin.getByText('停用客户')).toBeVisible()
  expect((await a.request.get(api+'overview')).status()).toBe(401)
  execFileSync('uv',['run','python','scripts/gwctl.py','--tenant','test-self','balance','verify'],{cwd:'..',stdio:'ignore',env:{...process.env,DATABASE_URL:`sqlite+aiosqlite:///${process.env.PORTAL_TEST_DIR}/gateway_test.sqlite3`}})
  await Promise.all([a.close(),b.close(),peer.close()])
})

import { randomBytes } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'
import { backend } from './local'

const company = '同名企业（演练）'
const model = 'exercise-a-model'

async function login(page: Page, name: string, password = process.env.E2E_PASS!) {
  await page.goto('/login')
  await page.getByLabel('用户名或邮箱').fill(name)
  await page.locator('input[type=password]').fill(password)
  await page.getByRole('button', {name:'登录'}).click()
  await expect(page.getByRole('heading', {name: /^(租户|客户)工作区$/})).toBeVisible()
}

async function create(page: Page, name: string) {
  await page.goto('/admin/customers')
  await page.getByRole('button', {name:/新建客户/}).click()
  await page.getByPlaceholder('请输入企业或个人名称').fill(name)
  await page.getByText('确认创建').click()
  await expect(page.getByRole('heading', {name})).toBeVisible()
  await expect(page.getByText(/当前余额|资金账户|用量与消费/)).toHaveCount(0)
  return page.url().split('/').pop()!
}

async function closeSecret(page: Page) {
  const plaintext = await page.getByTestId('issued-key').innerText()
  await page.getByText('我已安全保存').click()
  await page.getByRole('button', {name:'确认关闭'}).press('Enter')
  await expect(page.getByTestId('issued-key')).toHaveCount(0)
  const response = await fetch(`${backend}/v1/models`, {headers:{Authorization:`Bearer ${plaintext}`}})
  await response.body?.cancel()
  expect([401,403]).toContain(response.status)
}

test('同库同名企业、模型授权和共享名额隔离', async ({page:a, browser}) => {
  const b = await browser.newPage()
  const member = await browser.newPage()
  const requested: string[] = []
  for (const page of [a,b,member]) page.on('request', req => {
    const path = new URL(req.url()).pathname
    if (path.startsWith('/api/')) requested.push(path)
  })
  await login(a,'exercise-a')
  await login(b,'exercise-b')
  await create(a, '第二企业（演练）')
  const a1 = await create(a,company)
  const b1 = await create(b,company)
  expect(a1).not.toBe(b1)
  for (const [page, own, foreign] of [[a,a1,b1], [b,b1,a1]] as const) {
    const list = await (await page.request.get('/api/admin/customers?q=' + encodeURIComponent(company))).json()
    expect(list.total).toBe(1)
    expect(list.items[0].id).toBe(own)
    expect((await page.request.get('/api/admin/customers/' + foreign)).status()).toBe(404)
    await expect(page.locator('nav').getByText(/资金管理|经营报表|模型管理/)).toHaveCount(0)
  }
  // A collision discloses neither the matching field nor the owning work area.
  await b.getByText('邀请登录').click()
  await b.getByPlaceholder('不含 @').fill('exercise-a')
  await b.getByPlaceholder('用作登录账号，不会自动发信').fill('unused@example.org')
  await b.getByPlaceholder('账号持有人的姓名或称呼').fill('模拟成员')
  await b.getByText('生成邀请链接').click()
  await expect(b.getByText('该账号组合不可用，请核对后重试。')).toBeVisible()
  await expect(b.getByText('甲方演练')).toHaveCount(0)
  await b.getByRole('button',{name:'取消'}).click()
  await a.getByText('编辑授权策略',{exact:true}).click()
  const dialog = a.getByRole('dialog')
  await dialog.getByText(/允许同一客户/).click()
  await dialog.getByText(model,{exact:true}).click()
  await expect(dialog.getByText(/exercise-b-model|deepseek/i)).toHaveCount(0)
  await dialog.getByLabel('有效 Key 上限').fill('2')
  await dialog.getByLabel('变更原因').fill('隔离演练')
  await dialog.getByRole('button',{name:'预览变更'}).press('Enter')
  await dialog.getByRole('button',{name:'确认保存策略'}).press('Enter')
  await expect(a.getByText(/自助管理已开启/)).toBeVisible()
  for (const width of [1360,390]) {
    await a.setViewportSize({width,height:860})
    await expect(a.getByRole('dialog')).toHaveCount(0)
    expect(await a.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
    if (process.env.MT_SCREEN_DIR) await a.screenshot({path:`${process.env.MT_SCREEN_DIR}/enterprise-${width}.png`,animations:'disabled',fullPage:true,
      mask:[a.locator('header > div:has(.ant-avatar)'), a.getByText(a1,{exact:true})]})
  }
  await a.setViewportSize({width:1360,height:860})
  await a.getByText('邀请登录').click()
  await a.getByPlaceholder('不含 @').fill('exercise-member')
  await a.getByPlaceholder('用作登录账号，不会自动发信').fill('exercise-member@example.org')
  await a.getByPlaceholder('账号持有人的姓名或称呼').fill('演练成员')
  await a.getByText('生成邀请链接').click()
  const link = await a.getByRole('textbox',{name:'一次性链接', exact:true}).inputValue()
  await a.getByText('完成',{exact:true}).click()
  const password = randomBytes(20).toString('hex')
  await member.goto(link)
  await member.getByPlaceholder('12～128 个字符').fill(password)
  await member.getByPlaceholder('请再次输入新密码').fill(password)
  await member.getByRole('button',{name:'激活账号'}).click()
  await expect(member.getByText('欢迎登录')).toBeVisible()
  await login(member,'exercise-member',password)
  await expect(member.getByText('企业授权')).toBeVisible()
  await a.goto('/admin/customers/' + a1)
  await a.getByText('签发 Key',{exact:true}).click()
  await a.getByPlaceholder('例如：生产环境').fill('管理员签发')
  await expect(dialog.getByText(/全部当前及未来模型/)).toHaveCount(0)
  await a.getByRole('combobox',{name:/允许模型/}).press('ArrowDown')
  await a.getByRole('option',{name:model}).click()
  await a.keyboard.press('Escape')
  await a.getByText('确认签发').click()
  await closeSecret(a)
  await member.getByText('查看企业 Key').click()
  await expect(member.getByText('管理员签发')).toBeVisible()
  await member.getByText('创建 Key',{exact:true}).click()
  await member.getByLabel('Key 名称').fill('自助签发')
  await member.getByRole('dialog').getByText(model,{exact:true}).click()
  await member.getByRole('button',{name:'确认创建'}).press('Enter')
  await closeSecret(member)
  await expect(member.getByText(/名额已满/)).toBeVisible()
  await member.getByRole('article').filter({hasText:'管理员签发'}).getByText('吊销',{exact:true}).click()
  await member.getByRole('button',{name:'确认吊销'}).press('Enter')
  await expect(member.getByText('创建 Key',{exact:true})).toBeVisible()
  await b.goto('/admin/api-keys')
  await expect(b.getByText('暂无匹配的 Key')).toBeVisible()
  await member.goto('/console/orders')
  await expect(member.getByText('无访问权限')).toBeVisible()
  expect(requested.filter(path => /\/(overview|models|usage|funds|catalog|orders|reports)(\/|$)/.test(path))).toEqual([])
  await member.close()
  await b.close()
})

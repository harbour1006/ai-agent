import { expect, test, type Page } from '@playwright/test'
import { activate, invite, login } from './accounts'
import { readFileSync } from 'node:fs'

const forbidden = /成本|毛利|采购账号|deepseek|shared-flash|cmecloud|modelverse|<script[^>]+src="https?:|演示企业|#token=|\d+\.\d+\s*元/i
const paths = ['/', '/docs', '/docs/api', '/docs/access', '/pricing']
const heading = (page: Page) => page.getByRole('heading', { level: 1 })
const enter = (page: Page) => page.locator('header').getByRole('link', { name: '登录控制台' })

const raw = readFileSync('../STAGE-8I-TASKS.md', 'utf8').split('```text')[1].split('```')[0]
const approved = [...new Set(raw.trim().split(/[,\n]/).map(name => name.trim()))]

test('广场：四种宽度、导航、全名单及本地筛选', async ({ page, baseURL, context }) => {
  const blocked: string[] = []
  let square = false
  await page.route('**/*', route => {
    const req = route.request()
    const url = new URL(req.url())
    if (url.origin !== baseURL || ['xhr','fetch'].includes(req.resourceType()) ||
        /^\/(api|v1|mock|payments|healthz)\b|Workspace|Reports|Platform|Console|echarts/i.test(url.pathname) ||
        (!square && /\/Models[.-]|modelNames/.test(url.pathname))) {
      blocked.push(url.pathname)
      return route.abort()
    }
    return route.continue()
  })
  const shot = async (name: string) => {
    if (process.env.SQUARE_SCREEN_DIR) await page.screenshot({ path: `${process.env.SQUARE_SCREEN_DIR}/${name}.png` })
  }
  const search = page.getByRole('searchbox', { name: '模型名称' })
  const cards = page.locator('article h2')
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const nav = page.locator('header nav')
  for (const path of ['/', '/pricing', '/docs', '/docs/access', '/docs/api']) {
    await page.goto(path)
    await expect(heading(page)).toBeVisible()
    expect(await page.content()).not.toMatch(forbidden)
  }
  expect(blocked).toEqual([])
  square = true
  for (const width of [320, 390, 820, 1440]) {
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/')
    if (width < 1000) await button('导航菜单').click()
    await nav.getByText('模型广场').click()
    await expect(page).toHaveURL('/models')
    await expect(search).toBeVisible()
    if (width < 1000) await expect(nav).toBeHidden()
    await page.reload()
    await expect(cards).toHaveCount(12)
    await expect(page).toHaveTitle(/^模型广场 · /)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await shot(`models-${width}`)
    if (width < 1000) {
      await page.getByRole('combobox',{name:'模型系列'}).selectOption('Qwen')
      await page.getByRole('combobox',{name:'模型用途'}).selectOption('语音合成')
      await expect(cards).toHaveCount(2)
      await button('重置筛选').click()
      await button('下一页').click()
      await expect(cards.first()).toHaveText(approved[12])
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    }
  }
  expect(approved).toHaveLength(87)
  const seen: string[] = []
  for (let i = 0; i < 8; i++) {
    if (i) await button('下一页').press('Enter')
    await expect(cards).toHaveCount(i === 7 ? 3 : 12)
    seen.push(...await cards.allTextContents())
    expect(await page.content()).not.toMatch(/成本|毛利|采购账号|shared-flash|cmecloud|modelverse|演示企业|#token=|[¥￥]|\d+\s*元|试用|购买/i)
  }
  expect(seen).toEqual(approved)
  await expect(button('下一页')).toBeDisabled()
  for (const term of ['deepseek','  GLM-5.3  ','AITC-','Realtime']) {
    await search.fill(term)
    await expect(cards).toHaveText(approved.filter(n => n.toLowerCase().includes(term.trim().toLowerCase())))
  }
  await button('清空搜索').click()
  await expect(search).toBeFocused()
  await button('Qwen').press('Space')
  await button('下一页').click()
  await expect(cards.first()).toHaveText(approved.filter(n => /Qwen/.test(n))[12])
  await button('语音识别').click()
  await search.fill('Flash')
  await expect(cards).toHaveText(approved.filter(n => /Qwen.*ASR.*Flash/.test(n)))
  await shot('filtered')
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  const copy = page.locator('article button').first()
  await copy.press('Enter')
  await expect(page.getByText('已复制')).toBeVisible()
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(await cards.first().textContent())
  await page.evaluate(() => { navigator.clipboard.writeText = async () => { throw new DOMException('Denied') } })
  await copy.click()
  await expect(page.getByText(/复制失败/)).toBeVisible()
  await expect(page.getByText('已复制')).toHaveCount(0)
  await search.fill('not-a-display-model')
  await expect(page.getByText('没有找到匹配的模型')).toBeVisible()
  await expect(page).toHaveURL('/models')
  await shot('empty')
  await button('重置筛选').click()
  await expect(cards).toHaveText(approved.slice(0,12))
  await nav.getByText('模型与计费').click()
  await expect(heading(page)).toHaveText('模型与计费')
  await page.goBack()
  await expect(search).toBeVisible()
  await nav.getByText('接入文档').click()
  await expect(heading(page)).toHaveText('快速开始')
  expect(blocked).toEqual([])
})

test('公开页直达和刷新：阻断业务网络，检查三种宽度及静态内容', async ({ page, baseURL }) => {
  const unexpected: string[] = []
  await page.route('**/*', route => {
    const url = new URL(route.request().url())
    const privatePath = /^\/(api|v1|mock|payments|healthz)(\/|$)|\/src\/(Workspace|Reports|Platform|App\.tsx|Console|api\.ts)|echarts/i
    if (url.origin !== baseURL || privatePath.test(url.pathname)) {
      unexpected.push(url.pathname)
      return route.abort()
    }
    return route.continue()
  })
  for (const path of paths) {
    await page.goto(path)
    await expect(heading(page)).toBeVisible()
    await page.reload()
    await expect(heading(page)).toBeVisible()
    await expect(page).toHaveURL(path)
    expect(await page.content()).not.toMatch(forbidden)
    await expect(page.locator('input,textarea,iframe')).toHaveCount(0)
    for (const width of [1440, 820, 390]) {
      await page.setViewportSize({ width, height: 900 })
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
      if (process.env.SITE_SCREEN_DIR && width !== 820) {
        const file = path === '/' ? 'home' : path.slice(1).replace('/', '-')
        await page.screenshot({ path: `${process.env.SITE_SCREEN_DIR}/${file}-${width}.png`, fullPage: true, animations: 'disabled' })
      }
    }
  }
  expect(unexpected).toEqual([])
})

test('窄屏导航、键盘切换、FAQ 与文档深链接', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/')
  const menu = page.getByRole('button', { name: '导航菜单' })
  await menu.click()
  await menu.press('Escape')
  await expect(menu).toBeFocused()
  await menu.click()
  await page.getByRole('link', { name: '应用场景' }).click()
  await expect(page.locator('#scenes')).toBeFocused()
  await page.getByRole('tab', { name: '客服辅助' }).press('ArrowRight')
  await expect(page.getByRole('tabpanel')).toContainText('文章提纲')
  await page.getByRole('tab', { name: '内容创作' }).press('End')
  await expect(page.getByRole('tabpanel')).toContainText('逻辑说明')
  await page.getByText('余额不足或请求失败怎么办？').click()
  await page.getByRole('link', { name: '查看排查建议' }).click()
  await expect(page).toHaveURL('/docs/api#errors')
  await page.reload()
  await expect(page.locator('#errors')).toBeFocused()
  expect((await page.locator('#errors').boundingBox())!.y).toBeGreaterThanOrEqual(64)
  await page.getByText('中断费用说明', { exact: false }).click()
  await expect(page.locator('#interrupt')).toBeFocused()
  await page.goto('/unknown')
  await page.getByRole('link', { name: '返回首页' }).click()
  await expect(heading(page)).toContainText('企业模型 API')
})

test('复制当前模板，不请求模型、不包含私有信息', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read','clipboard-write'])
  const calls: string[] = []
  page.on('request', r => { if (['fetch','xhr'].includes(r.resourceType())) calls.push(r.method()) })
  await page.goto('/')
  await page.getByRole('link', { name: /开发者接入/ }).click()
  await page.getByRole('link', { name: '查询 Key 可用模型' }).click()
  await page.getByRole('button', { name: '复制模型列表' }).click()
  expect(await page.evaluate(() => navigator.clipboard.readText())).toContain('<BASE_URL>/models')
  for (const language of ['curl', 'Python']) {
    await page.getByRole('button', { name: language, exact: true }).click()
    for (const mode of ['非流式', '流式']) {
      await page.getByRole('button', { name: mode, exact: true }).click()
      await page.getByRole('button', { name: '复制对话示例' }).click()
      const text = await page.evaluate(() => navigator.clipboard.readText())
      expect(text).toBe(await page.locator('pre').last().textContent())
      expect(text).not.toMatch(forbidden)
      expect(text).not.toContain('/v1')
      for (const field of ['BASE_URL','API_KEY','MODEL_ID','MESSAGE']) expect(text.split(`<${field}>`)).toHaveLength(2)
      expect(text.toLowerCase()).toContain((language === 'curl' ? '"stream": ' : 'stream=') + (mode === '流式'))
    }
  }
  expect(calls).toEqual([])
})

test('五类身份从官网返回原工作区，退出后后退不得恢复身份', async ({ page, browser }) => {
  test.setTimeout(120000)
  await page.goto('/?tenant=other&next=https://invalid.example')
  await enter(page).click()
  await expect(page).toHaveURL('/login')
  await login(page, 'admin', process.env.E2E_PASS!)
  const platform = await browser.newPage()
  await login(platform, 'platform', process.env.E2E_PASS!, '租户管理')
  const roles: [Page, string, string][] = [[page, '/admin', '运营首页'], [platform, '/platform', '租户管理']]
  for (const role of ['运营管理员', '财务管理员', '客户'] as const) {
    const user = `site${roles.length}`
    const link = await invite(page, user, `验收${user}`, role)
    const title = role === '客户' ? '客户工作区' : '运营首页'
    const session = await activate(browser, link, user, title)
    expect(new URL(session.url()).hash).toBe('')
    roles.push([session, role === '客户' ? '/console' : '/admin', title])
  }
  for (const [session, path, title] of roles) {
    await session.getByRole('link',{name:'返回官网'}).click()
    await expect(heading(session)).toContainText('企业模型 API')
    const requests: string[] = []
    const watch = (req: import('@playwright/test').Request) => {
      if (new URL(req.url()).pathname.startsWith('/api/')) requests.push(req.method())
    }
    session.on('request', watch)
    await session.reload()
    await expect(heading(session)).toContainText('企业模型 API')
    await session.getByRole('link', {name:/费用核对/}).click()
    await expect(heading(session)).toHaveText('模型与计费')
    expect(await session.content()).not.toMatch(forbidden)
    await expect(session.locator('body')).not.toContainText(/验收site|运营首页|客户工作区|退出登录/)
    await session.locator('header nav').getByText('模型广场').click()
    await expect(session.locator('article h2')).toHaveText(approved.slice(0,12))
    await expect(session.locator('body')).not.toContainText(/验收site|运营首页|客户工作区|退出登录/)
    await session.goBack()
    await expect(heading(session)).toHaveText('模型与计费')
    session.off('request', watch)
    expect(requests).toEqual([])
    await enter(session).click()
    await expect(session).toHaveURL(path)
    await expect(session.getByRole('heading',{name:title})).toBeVisible()
    await session.getByRole('button',{name:'退出登录'}).click()
    await expect(session).toHaveURL('/login')
    await session.goBack()
    await expect(heading(session)).toHaveText('模型与计费')
    await enter(session).click()
    await expect(session).toHaveURL('/login')
  }
})

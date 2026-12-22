import { expect, test, type Browser, type Page } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { randomBytes } from 'node:crypto'

const fixtureText = readFileSync('../tests/fixtures/upstream_detail/detail_2026-12-17.json', 'utf8')
const todayShanghai = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date())
const manifestText = JSON.stringify({
  date: '2026-12-17', scope: 'all', complete: true, total: 2, pages: ['page.json'],
})

async function login(page: Page, username: string, password: string, heading = '运营首页') {
  await page.goto('/login')
  await page.getByLabel('用户名或邮箱').fill(username)
  await page.locator('input[type=password]').fill(password)
  await page.getByRole('button', { name: '登录' }).click()
  await expect(page.getByRole('heading', { name: heading })).toBeVisible()
}

async function shot(page: Page, name: string) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  if (!process.env.PREVIEW_DIR) return
  await page.screenshot({
    path: `${process.env.PREVIEW_DIR}/8e-${name}.png`, animations: 'disabled', fullPage: true,
    mask: [page.locator('header > div:has(.ant-avatar)')], maskColor: '#e4eaf5',
  })
}

async function setRange(page: Page, from: string, to: string) {
  const start = page.getByLabel('开始日期')
  if (!(await start.isVisible().catch(() => false))) {
    await page.getByText('自定义', { exact: true }).click()
    await expect(start).toBeVisible()
  }
  await start.fill(from)
  await page.getByLabel('结束日期').fill(to)
}

async function invite(page: Page, username: string, display: string, role: '运营管理员' | '财务管理员' | '客户') {
  await page.locator('nav').getByRole('link', { name: '账号管理' }).click()
  await page.getByRole('button', { name: /新建邀请/ }).click()
  await page.getByPlaceholder('不含 @').fill(username)
  await page.getByPlaceholder('用作登录账号，不会自动发信').fill(`${username}@example.org`)
  await page.getByPlaceholder('账号持有人的姓名或称呼').fill(display)
  const dialog = page.getByRole('dialog')
  if (role === '客户') {
    await dialog.getByRole('combobox', { name: /所属客户/ }).press('ArrowDown')
    await page.getByRole('option', { name: /演示企业/ }).click()
  } else {
    await dialog.getByRole('combobox', { name: '角色' }).press('ArrowDown')
    await page.locator('.ant-select-item-option').filter({ hasText: role }).click()
  }
  await page.getByText('生成邀请链接').click()
  const link = await page.getByRole('textbox', { name: '一次性链接', exact: true }).inputValue()
  await page.getByText('完成', { exact: true }).click()
  return link
}

async function activate(browser: Browser, link: string, username: string, heading = '运营首页') {
  const page = await browser.newPage()
  const password = randomBytes(20).toString('hex')
  await page.goto(link)
  await page.getByPlaceholder('12～128 个字符').fill(password)
  await page.getByPlaceholder('请再次输入新密码').fill(password)
  await page.getByRole('button', { name: '激活账号' }).click()
  await expect(page.getByText('欢迎登录')).toBeVisible()
  await login(page, username, password, heading)
  return page
}

test('管理员联调：用量、经营报表、上游余额、对账上传复核与审计', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 850 })
  await login(page, 'admin', process.env.E2E_PASS!)

  // 用量查询与详情
  await page.locator('nav').getByRole('link', { name: '用量查询' }).click()
  await expect(page.getByRole('heading', { name: '用量查询' })).toBeVisible()
  await setRange(page, '2026-12-15', '2026-12-20')
  await expect(page.getByRole('row').filter({ hasText: 'req_demo_a' })).toBeVisible()
  await expect(page.getByRole('row').filter({ hasText: 'req_demo_c' })).toBeVisible()
  await page.getByLabel('结果').selectOption('completed')
  await page.getByRole('button', { name: '查询' }).click()
  await expect(page.getByText(/共 2 条/).first()).toBeVisible()
  await page.getByRole('button', { name: '重置' }).click()
  await expect(page.getByRole('row').filter({ hasText: 'req_demo_c' })).toBeVisible()
  await page.getByRole('row').filter({ hasText: 'req_demo_a' }).getByRole('button', { name: /详情/ }).click()
  const drawer = page.locator('.ant-drawer')
  await expect(drawer.getByText('内部请求 ID')).toBeVisible()
  await expect(drawer.getByText('上游请求 ID')).toBeVisible()
  await expect(drawer.getByText('req_demo_a')).toBeVisible()
  await page.locator('.ant-drawer-close').click()
  await expect(drawer).toHaveCount(0)
  await shot(page, 'usage')
  await page.setViewportSize({ width: 390, height: 844 })
  await shot(page, 'usage-mobile')
  await page.setViewportSize({ width: 1280, height: 850 })

  // 经营报表
  await page.locator('nav').getByRole('link', { name: '经营报表' }).click()
  await expect(page.getByRole('heading', { name: '经营报表' })).toBeVisible()
  await setRange(page, '2026-12-15', '2026-12-20')
  await expect(page.getByText('2/3').first()).toBeVisible()
  await expect(page.getByText('0.00060400').first()).toBeVisible()
  await expect(page.getByText('不适用').first()).toBeVisible()
  await shot(page, 'reports')
  await page.setViewportSize({ width: 390, height: 844 })
  await shot(page, 'reports-mobile')
  await page.setViewportSize({ width: 1280, height: 850 })

  // 上游余额快照
  await page.locator('nav').getByRole('link', { name: '上游余额' }).click()
  await expect(page.getByRole('heading', { name: '上游余额' })).toBeVisible()
  await expect(page.getByText('估算值，非官方实时余额')).toBeVisible()
  await expect(page.getByText('不可估算（需先录入快照）')).toBeVisible()
  await expect(page.getByText('暂无上游余额快照')).toBeVisible()
  await page.getByLabel('余额金额（元）').fill('10.500000')
  await page.getByLabel('观测时间（北京时间，可选）').fill('2026-12-17T00:00')
  await page.getByRole('button', { name: '核对并录入' }).click()
  const balanceDialog = page.getByRole('dialog')
  await expect(balanceDialog.getByText('10.500000')).toBeVisible()
  await balanceDialog.getByRole('button', { name: '确认录入' }).click()
  await expect(page.getByText('已录入上游余额快照：10.500000 元。')).toBeVisible()
  await expect(page.getByRole('table', { name: '上游余额快照历史' }).getByText('10.500000')).toBeVisible()
  await expect(page.getByText('10.49939600')).toBeVisible()
  await shot(page, 'balances')
  await page.setViewportSize({ width: 390, height: 844 })
  await shot(page, 'balances-mobile')
  await page.setViewportSize({ width: 1280, height: 850 })

  // 完整日账上传 + 差异复核
  await page.locator('nav').getByRole('link', { name: '对账管理' }).click()
  await expect(page.getByRole('heading', { name: '对账管理' })).toBeVisible()
  await setRange(page, '2026-12-15', '2026-12-20')
  await page.getByLabel('选择 manifest.json').setInputFiles({
    name: 'manifest.json', mimeType: 'application/json', buffer: Buffer.from(manifestText),
  })
  await expect(page.getByText('2026-12-17').first()).toBeVisible()
  await expect(page.getByText('0 / 1')).toBeVisible()
  await expect(page.getByText('缺少分页文件：page.json')).toBeVisible()
  await expect(page.getByRole('button', { name: '确认提交核对' })).toBeDisabled()
  await page.getByLabel('选择全部分页文件').setInputFiles({
    name: 'page.json', mimeType: 'application/json', buffer: Buffer.from(fixtureText),
  })
  await expect(page.getByText('1 / 1')).toBeVisible()
  await expect(page.getByText('校验通过，请点击“确认提交核对”核对信息并提交。')).toBeVisible()
  await expect(page.getByText('"body"')).toHaveCount(0)
  await shot(page, 'reconciliation-upload')
  await page.getByRole('button', { name: '确认提交核对' }).click()
  const uploadDialog = page.getByRole('dialog')
  await expect(uploadDialog.getByText('确认上传完整日账')).toBeVisible()
  await shot(page, 'reconciliation-confirm')
  await uploadDialog.getByRole('button', { name: '确认上传并核对' }).click()
  await expect(page.getByText(/上传核对完成/)).toBeVisible()
  await expect(page.getByRole('heading', { name: '批次 2026-12-17' })).toBeVisible()
  const finding = page.getByRole('article').filter({ hasText: '缺少请求标识' })
  await expect(finding).toBeVisible()
  await expect(finding.getByText('req_demo_c')).toBeVisible()
  await expect(page.getByText('尚未复核')).toBeVisible()
  await shot(page, 'run-detail')
  await finding.getByRole('button', { name: '复核', exact: true }).click()
  const reviewDialog = page.getByRole('dialog')
  await expect(reviewDialog.getByText('原批次')).toBeVisible()
  await expect(reviewDialog.getByText('req_demo_c')).toBeVisible()
  await reviewDialog.getByLabel('复核结论').selectOption('no_adjustment')
  await reviewDialog.getByLabel('复核原因').fill('演示核对，无需调整')
  await reviewDialog.getByRole('button', { name: '核对并继续' }).click()
  await expect(reviewDialog.getByText('确认追加复核？')).toBeVisible()
  await shot(page, 'review-confirm')
  await reviewDialog.getByRole('button', { name: '确认提交复核' }).click()
  await expect(page.getByText('复核结论已追加，原差异与账务数据未修改。')).toBeVisible()
  await expect(finding.getByText(/最新：已说明，不调整账务/)).toBeVisible()
  await expect(finding.getByText('演示核对，无需调整')).toBeVisible()
  await shot(page, 'run-reviewed')
  await page.setViewportSize({ width: 390, height: 844 })
  await shot(page, 'run-reviewed-mobile')
  await page.setViewportSize({ width: 1280, height: 850 })

  // 审计查询
  await page.locator('nav').getByRole('link', { name: '审计查询' }).click()
  await expect(page.getByRole('heading', { name: '审计查询' })).toBeVisible()
  await setRange(page, '2026-12-15', todayShanghai)
  await page.getByLabel('动作').fill('reconcile.review')
  await page.getByRole('button', { name: '查询' }).click()
  await expect(page.getByRole('row').filter({ hasText: 'reconcile.review' }).first()).toBeVisible()
  await expect(page.getByText('网页（web）').first()).toBeVisible()
  await shot(page, 'audit')
  await page.setViewportSize({ width: 390, height: 844 })
  await shot(page, 'audit-mobile')
})

test('角色边界：运营脱敏只读、财务财务视图、客户全部拒绝', async ({ page, browser }) => {
  await login(page, 'admin', process.env.E2E_PASS!)
  const operatorLink = await invite(page, 'ops8e', '运营验收', '运营管理员')
  const financeLink = await invite(page, 'fin8e', '财务验收', '财务管理员')
  const customerLink = await invite(page, 'cust8e', '客户验收', '客户')
  const operator = await activate(browser, operatorLink, 'ops8e')
  const finance = await activate(browser, financeLink, 'fin8e')
  const customer = await activate(browser, customerLink, 'cust8e', '客户工作区')
  await operator.setViewportSize({ width: 1280, height: 850 })
  await finance.setViewportSize({ width: 1280, height: 850 })

  // 运营：可见用量/报表/脱敏对账，不可见余额、审计与上传复核
  await operator.locator('nav').getByRole('link', { name: '用量查询' }).click()
  await expect(operator.getByRole('heading', { name: '用量查询' })).toBeVisible()
  await setRange(operator, '2026-12-15', '2026-12-20')
  await expect(operator.getByRole('row').filter({ hasText: '演示 Key' }).first()).toBeVisible()
  await expect(operator.getByRole('columnheader', { name: '请求 ID' })).toHaveCount(0)
  await expect(operator.getByRole('columnheader', { name: '成本（元）' })).toHaveCount(0)
  await expect(operator.getByLabel('请求 ID')).toHaveCount(0)
  await expect(operator.getByLabel('Key ID')).toBeVisible()
  await expect(operator.getByText('0.00030200').first()).toBeVisible()
  await shot(operator, 'usage-operator')
  await operator.locator('nav').getByRole('link', { name: '经营报表' }).click()
  await expect(operator.getByRole('heading', { name: '经营报表' })).toBeVisible()
  await setRange(operator, '2026-12-15', '2026-12-20')
  await expect(operator.getByText('2/3').first()).toBeVisible()
  await expect(operator.getByRole('tab', { name: '上游余额' })).toHaveCount(0)
  await expect(operator.getByRole('columnheader', { name: '估算成本（元）' })).toHaveCount(0)
  await expect(operator.locator('nav').getByRole('link', { name: '上游余额' })).toHaveCount(0)
  await expect(operator.locator('nav').getByRole('link', { name: '审计查询' })).toHaveCount(0)
  await operator.locator('nav').getByRole('link', { name: '对账管理' }).click()
  await expect(operator.getByRole('heading', { name: '对账管理' })).toBeVisible()
  await expect(operator.getByText('运营只读脱敏视图')).toBeVisible()
  await expect(operator.getByLabel('选择 manifest.json')).toHaveCount(0)
  await expect(operator.getByRole('button', { name: /复核/ })).toHaveCount(0)
  await operator.goto('/admin/balances')
  await expect(operator.getByText('无访问权限').first()).toBeVisible()
  await operator.goto('/admin/audit')
  await expect(operator.getByText('无访问权限').first()).toBeVisible()
  expect((await operator.request.get('/api/admin/upstream-balances')).status()).toBe(403)
  expect((await operator.request.get('/api/admin/audit')).status()).toBe(403)
  const operatorUsage = await (await operator.request.get('/api/admin/usage?date_from=2026-12-15&date_to=2026-12-20')).json()
  expect(operatorUsage.items.length).toBeGreaterThan(0)
  expect(JSON.stringify(operatorUsage)).not.toMatch(/cost_amount|request_id|upstream_request_id/)
  const operatorReport = await (await operator.request.get('/api/admin/reports/operations?date_from=2026-12-15&date_to=2026-12-20')).json()
  expect(operatorReport.financial).toBe(false)
  expect(operatorReport.summary).not.toHaveProperty('known_cost')

  // 财务：可看成本/余额/财务审计，但无 Key 字段
  await expect(finance.locator('nav').getByRole('link', { name: '上游余额' })).toBeVisible()
  await expect(finance.locator('nav').getByRole('link', { name: '审计查询' })).toBeVisible()
  await expect(finance.locator('nav').getByRole('link', { name: 'API Key 管理' })).toHaveCount(0)
  await finance.locator('nav').getByRole('link', { name: '用量查询' }).click()
  await expect(finance.getByRole('heading', { name: '用量查询' })).toBeVisible()
  await setRange(finance, '2026-12-15', '2026-12-20')
  await expect(finance.getByRole('columnheader', { name: '成本（元）' })).toBeVisible()
  await expect(finance.getByLabel('Key ID')).toHaveCount(0)
  await expect(finance.getByLabel('请求 ID')).toBeVisible()
  await expect(finance.getByRole('row').filter({ hasText: 'req_demo_a' })).toBeVisible()
  await finance.locator('nav').getByRole('link', { name: '审计查询' }).click()
  await expect(finance.getByRole('heading', { name: '审计查询' })).toBeVisible()
  await setRange(finance, '2026-12-15', todayShanghai)
  await expect(finance.getByRole('row').filter({ hasText: 'balance.credit' }).first()).toBeVisible()
  await expect(finance.getByText('CLI（cli）').first()).toBeVisible()
  const audit = await (await finance.request.get(`/api/admin/audit?date_from=2026-12-15&date_to=${todayShanghai}`)).json()
  expect(audit.items.some((item: { action: string }) => item.action === 'balance.credit')).toBe(true)
  expect(audit.items.every((item: { action: string }) => item.action !== 'user.login')).toBe(true)
  await shot(finance, 'audit-finance')

  // 客户：管理页与 API 全部拒绝
  await expect(customer.locator('nav').getByRole('link', { name: '用量查询' })).toHaveCount(0)
  await expect(customer.locator('nav').getByRole('link', { name: '经营报表' })).toHaveCount(0)
  await expect(customer.locator('nav').getByRole('link', { name: '对账管理' })).toHaveCount(0)
  for (const path of ['/admin/usage', '/admin/reports', '/admin/balances', '/admin/reconciliation', '/admin/audit']) {
    await customer.goto(path)
    await expect(customer.getByText('无访问权限').first()).toBeVisible()
  }
  for (const path of ['/api/admin/usage', '/api/admin/reports/operations', '/api/admin/reconciliation/runs', '/api/admin/upstream-balances', '/api/admin/audit']) {
    expect((await customer.request.get(path)).status()).toBe(403)
  }
  await operator.close()
  await finance.close()
  await customer.close()
})

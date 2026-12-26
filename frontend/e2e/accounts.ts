import { expect, type Browser, type Page } from '@playwright/test'
import { randomBytes } from 'node:crypto'

export async function login(page: Page, username: string, password: string, heading = '运营首页') {
  await page.goto('/login')
  await page.getByLabel('用户名或邮箱').fill(username)
  await page.locator('input[type=password]').fill(password)
  await page.getByRole('button', { name: '登录' }).click()
  await expect(page.getByRole('heading', { name: heading })).toBeVisible()
}

export async function invite(page: Page, username: string, display: string, role: '运营管理员' | '财务管理员' | '客户') {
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

export async function activate(browser: Browser, link: string, username: string, heading = '运营首页') {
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

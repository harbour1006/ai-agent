import { expect, type Page } from '@playwright/test'

export const model = 'shared-flash'

export async function login(page: Page, login: string, password = process.env.E2E_PASS!, heading:RegExp = /^(租户工作区|客户工作区|租户管理)$/) {
  await page.goto('/login')
  await page.getByLabel('用户名或邮箱').fill(login)
  await page.locator('input[type=password]').fill(password)
  await page.getByRole('button',{name:'登录'}).click()
  await expect(page.getByRole('heading',{name:heading})).toBeVisible()
}

export async function picture(page: Page, name: string) {
  for (const width of [1360,390]) {
    await page.setViewportSize({width,height:860})
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
    if (process.env.MT_SCREEN_DIR) await page.screenshot({path:`${process.env.MT_SCREEN_DIR}/${name}-${width}.png`,animations:'disabled',fullPage:true,
      mask:[page.locator('header > div:has(.ant-avatar)'),page.locator('main small').filter({hasText:/请求 ID|[0-9a-f]{8}-[0-9a-f]{4}-/i})]})
  }
  await page.setViewportSize({width:1360,height:860})
}

export async function purchase(page: Page, label: string, version?: number) {
  await page.getByRole('button',{name:label,exact:true}).click()
  const dialog=page.getByRole('dialog')
  if (version) await dialog.getByText(`版本 ${version}`,{exact:true}).click()
  await dialog.getByLabel('变更原因').fill('本机核验')
  await dialog.getByText('已核对目标和操作影响').click()
  await dialog.getByText('确认'+label,{exact:true}).click()
  await expect(dialog).toHaveCount(0)
}

export async function submitCatalog(page: Page) {
  const dialog=page.getByRole('dialog')
  await dialog.getByLabel('变更原因').fill('独立演练')
  await dialog.getByText('预览变更').click()
  await dialog.getByText('确认提交').click()
  await expect(dialog).toHaveCount(0)
}

export async function publish(page:Page, sale:string[]) {
  await page.getByRole('link',{name:'模型管理'}).click()
  await expect(page.getByText('暂无模型',{exact:true})).toBeVisible()
  await page.getByText('新建模型',{exact:true}).click()
  const dialog=page.getByRole('dialog')
  await dialog.getByLabel(/对外 ID/).fill(model)
  await dialog.getByLabel('展示名称').fill('同名测试模型')
  await dialog.getByLabel(/默认输出上限/).fill('2048')
  for (const [i,name] of ['输入','缓存','输出'].entries()) {
    await dialog.getByLabel(`售价 · ${name}`).fill(sale[i])
    await dialog.getByLabel(`成本 · ${name}`).fill(['2','0.04','8'][i])
  }
  await submitCatalog(page)
  await page.getByRole('article').getByText('上架',{exact:true}).click()
  await submitCatalog(page)
  await expect(page.getByText('已上架',{exact:true})).toBeVisible()
  await page.getByRole('link',{name:'价格管理'}).click()
  await expect(page.locator('tbody tr').first().locator('td')).toHaveText(sale)
}

export async function invite(page:Page, employee:string) {
  await page.getByText('邀请登录').click()
  await page.getByPlaceholder('不含 @').fill(employee)
  await page.getByPlaceholder('用作登录账号，不会自动发信').fill(employee+'@example.org')
  await page.getByPlaceholder('账号持有人的姓名或称呼').fill('演练成员')
  await page.getByText('生成邀请链接').click()
  const link=await page.getByRole('textbox',{name:'一次性链接',exact:true}).inputValue()
  await page.getByText('完成',{exact:true}).click()
  return {link, employee}
}

export async function issue(page:Page) {
  await page.getByText('创建 Key',{exact:true}).click()
  await page.getByLabel('Key 名称').fill('核价演练')
  await page.getByRole('dialog').getByText(model,{exact:true}).click()
  await page.getByRole('button',{name:'确认创建'}).press('Enter')
  const plaintext=await page.getByTestId('issued-key').innerText()
  await page.getByText('我已安全保存').click()
  await page.getByRole('button',{name:'确认关闭'}).press('Enter')
  return plaintext
}

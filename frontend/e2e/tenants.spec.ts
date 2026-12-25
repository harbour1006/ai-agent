import { expect, test, type Page } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { randomBytes } from 'node:crypto'

async function login(page: Page, name: string, password: string) {
  await page.goto('/login')
  await page.getByLabel('用户名或邮箱').fill(name)
  await page.locator('input[type=password]').fill(password)
  await page.getByRole('button', {name:'登录'}).click()
}

async function approve(page: Page, action: string) {
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('操作原因').fill('隔离演练')
  await dialog.getByRole('checkbox', {name:'已核对目标和操作影响'}).check()
  await dialog.getByRole('button',{name:`确认${action}`}).click()
  await expect(dialog.getByText('操作成功')).toBeVisible()
}

test('平台开通、独立核验、停用及窄屏隔离', async ({page,browser}) => {
  await login(page,'platform',process.env.E2E_PASS!)
  await expect(page.getByRole('heading',{name:'租户管理'})).toBeVisible()
  const dialog=page.getByRole('dialog')
  const done=async()=>{await dialog.getByRole('button',{name:'完成'}).click(); await expect(dialog).toBeHidden()}
  for (const [code,name] of [['north','北方演示'],['south','南方演示']]) {
    await page.getByRole('button',{name:'新建租户'}).click()
    await dialog.getByLabel('租户代码').fill(code)
    await dialog.getByLabel('租户名称').fill(name)
    await approve(page,'新建租户')
    await done()
    await page.getByRole('article').filter({hasText:name}).getByRole('button',{name:'启用'}).click()
    await approve(page,'启用')
    await done()
  }
  const north=page.getByRole('article').filter({hasText:'北方演示'})
  await north.getByRole('button',{name:'邀请首管'}).click()
  await dialog.getByLabel('用户名').fill('north')
  await dialog.getByLabel('邮箱').fill('north@example.org')
  await dialog.getByLabel('显示名').fill('北方管理员')
  await approve(page,'邀请首管')
  const link=await dialog.getByLabel('一次性链接').inputValue()
  await done()
  const member=await browser.newPage()
  await member.goto(link)
  const password=randomBytes(24).toString('hex')
  await member.getByPlaceholder('12～128 个字符').fill(password)
  await member.getByPlaceholder('请再次输入新密码').fill(password)
  await member.getByRole('button',{name:'激活账号'}).click()
  await expect(member.getByText(/链接无效/)).toBeVisible()
  const code=execFileSync('uv',['run','--offline','python','scripts/gwctl.py','user','first-admin-code','--tenant','north','--username','north','--email','north@example.org','--revision','3','--operator','verifier'],{
    cwd:'..',encoding:'utf8',input:'north/north\n',env:{...process.env,DATABASE_URL:`sqlite+aiosqlite:///${process.env.PORTAL_TEST_DIR}/gateway_test.sqlite3`},
  }).trim().split(/\s+/).at(-1)!
  await member.getByLabel('首位租户管理员激活码').fill(code)
  await member.getByRole('button',{name:'激活账号'}).click()
  await expect(member.getByText('欢迎登录')).toBeVisible()
  await login(member,'north',password)
  await expect(member.getByRole('heading',{name:'租户工作区'})).toBeVisible()
  await expect(member.getByText('客户管理')).toHaveCount(0)
  await member.goto('/admin/users')
  await expect(member.getByText('north@example.org')).toBeVisible()
  await expect(member.getByText('admin@example.org')).toHaveCount(0)
  await page.reload()
  await expect(north.getByText(/首管已开通/)).toBeVisible()
  for (const width of [1360,390]) {
    await page.setViewportSize({width,height:860})
    await expect(north).toBeVisible()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
    if(process.env.MT_SCREEN_DIR) await page.screenshot({path:`${process.env.MT_SCREEN_DIR}/platform-${width}.png`,animations:'disabled',fullPage:true,mask:[page.locator('header > div:has(.ant-avatar)')]})
  }
  await north.getByRole('button',{name:'停用'}).click()
  await expect(dialog.getByText(/影响 1 个账号/)).toBeVisible()
  await approve(page,'停用')
  await done()
  await member.reload()
  await expect(member.getByText('欢迎登录')).toBeVisible()
  await page.goto('/admin')
  await expect(page.getByText('无访问权限')).toBeVisible()
  await member.close()
})

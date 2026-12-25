import { randomBytes } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'
import { backend } from './local'

const model = 'shared-flash'

async function login(page: Page, login: string, password = process.env.E2E_PASS!) {
  await page.goto('/login')
  await page.getByLabel('用户名或邮箱').fill(login)
  await page.locator('input[type=password]').fill(password)
  await page.getByRole('button',{name:'登录'}).click()
  await expect(page.getByRole('heading',{name:/^(租户工作区|客户工作区|租户管理)$/})).toBeVisible()
}

async function picture(page: Page, name: string) {
  for (const width of [1360,390]) {
    await page.setViewportSize({width,height:860})
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
    if (process.env.MT_SCREEN_DIR) await page.screenshot({path:`${process.env.MT_SCREEN_DIR}/${name}-${width}.png`,animations:'disabled',fullPage:true,
      mask:[page.locator('header > div:has(.ant-avatar)'),page.locator('main small').filter({hasText:/请求 ID/})]})
  }
  await page.setViewportSize({width:1360,height:860})
}

async function purchase(page: Page, label: string, version?: number) {
  await page.getByRole('button',{name:label,exact:true}).click()
  const dialog=page.getByRole('dialog')
  if (version) await dialog.getByText(`版本 ${version}`,{exact:true}).click()
  await dialog.getByLabel('变更原因').fill('本机核验')
  await dialog.getByText('已核对目标和操作影响').click()
  await dialog.getByText('确认'+label,{exact:true}).click()
  await expect(dialog).toHaveCount(0)
}

async function submitCatalog(page: Page) {
  const dialog=page.getByRole('dialog')
  await dialog.getByLabel('变更原因').fill('独立演练')
  await dialog.getByText('预览变更').click()
  await dialog.getByText('确认提交').click()
  await expect(dialog).toHaveCount(0)
}

async function setup(page: Page, side: 'a'|'b', sale: string[]) {
  await login(page,`exercise-${side}`)
  await page.getByRole('link',{name:'采购管理'}).click()
  await expect(page.locator('nav').getByText(/资金管理|渠道管理|经营报表/)).toHaveCount(0)
  await expect(page.getByRole('button',{name:'启用渠道',exact:true})).toBeDisabled()
  await purchase(page,'绑定账号',1)
  await purchase(page,'登记订购')
  await purchase(page,'启用渠道')
  await expect(page.getByText('已启用 · 已就绪',{exact:true})).toBeVisible()
  if (side==='a') await picture(page,'procurement')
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
  if (side==='a') await picture(page,'tenant-prices')
  await page.getByRole('link',{name:'客户管理'}).click()
  await page.getByRole('link',{name:side==='a'?'甲方一企':'乙方一企'}).click()
  await page.getByText('编辑授权策略',{exact:true}).click()
  await dialog.getByText(/允许同一客户/).click()
  await dialog.getByText(model,{exact:true}).click()
  await dialog.getByLabel('变更原因').fill('复核测试账户')
  await dialog.getByRole('button',{name:'预览变更'}).press('Enter')
  await dialog.getByRole('button',{name:'确认保存策略'}).press('Enter')
  await expect(page.getByText(/测试策略已复核/)).toBeVisible()
  await page.getByText('邀请登录').click()
  const employee=`test-member-${side}`
  await page.getByPlaceholder('不含 @').fill(employee)
  await page.getByPlaceholder('用作登录账号，不会自动发信').fill(employee+'@example.org')
  await page.getByPlaceholder('账号持有人的姓名或称呼').fill('演练成员')
  await page.getByText('生成邀请链接').click()
  const link=await page.getByRole('textbox',{name:'一次性链接',exact:true}).inputValue()
  await page.getByText('完成',{exact:true}).click()
  return {link, employee}
}

async function verify(page:Page, member:{link:string;employee:string}, price:string, micro:number, balance:string) {
  const password=randomBytes(20).toString('hex')
  await page.goto(member.link)
  await page.getByPlaceholder('12～128 个字符').fill(password)
  await page.getByPlaceholder('请再次输入新密码').fill(password)
  await page.getByRole('button',{name:'激活账号'}).click()
  await expect(page.getByText('欢迎登录')).toBeVisible()
  await login(page,member.employee,password)
  await page.getByText('核对模型与售价').click()
  await expect(page.getByRole('cell',{name:model})).toBeVisible()
  await expect(page.getByRole('cell',{name:price,exact:true})).toBeVisible()
  await expect(page.locator('main').getByText(/成本|上游账号|凭据版本/)).toHaveCount(0)
  await page.getByRole('link',{name:'API Key 管理'}).click()
  await page.getByText('创建 Key',{exact:true}).click()
  await page.getByLabel('Key 名称').fill('核价演练')
  await page.getByRole('dialog').getByText(model,{exact:true}).click()
  await page.getByRole('button',{name:'确认创建'}).press('Enter')
  const plaintext=await page.getByTestId('issued-key').innerText()
  await page.getByText('我已安全保存').click()
  await page.getByRole('button',{name:'确认关闭'}).press('Enter')
  await expect(page.getByText('本机测试用途')).toBeVisible()
  const headers={Authorization:`Bearer ${plaintext}`,'Content-Type':'application/json'}
  const list=await fetch(`${backend}/v1/models`,{headers,redirect:'error'})
  expect(list.status).toBe(200)
  expect((await list.json()).data.map((m:{id:string})=>m.id)).toEqual([model])
  const call=await fetch(`${backend}/v1/chat/completions`,{headers,method:'POST',redirect:'error',body:JSON.stringify({model,messages:[{role:'user',content:'test'}],max_tokens:50})})
  await call.text()
  expect(call.status).toBe(200)
  await page.getByRole('link',{name:'测试账户'}).click()
  await expect(page.getByText(`实扣 ${micro} 微元`)).toBeVisible()
  await expect(page.getByText(`测试余额：${balance} 元`)).toBeVisible()
  await expect(page.getByText('测试冻结：0.000000 元')).toBeVisible()
  expect((await page.request.get('/api/console/orders')).status()).toBe(403)
  expect((await page.request.get('/api/console/balance')).status()).toBe(403)
  return headers
}

test('本机独立采购、同名异价、企业测试账户与凭据轮换',async({page:a,browser})=>{
  test.setTimeout(150000)
  const b=await browser.newPage()
  const customerA=await browser.newPage()
  const customerB=await browser.newPage()
  const platform=await browser.newPage()
  try {
    const one=await setup(a,'a',['3.00','0.06','12.00'])
    const two=await setup(b,'b',['4.00','0.08','16.00'])
    const keyA=await verify(customerA,one,'0.06',711,'9.999289')
    const keyB=await verify(customerB,two,'0.08',948,'9.999052')
    await picture(customerA,'exercise-account')
    await a.goto('/admin/procurement')
    await purchase(a,'轮换凭据',2)
    await expect(a.getByText(/已绑定 · 凭据版本 2/)).toBeVisible()
    await purchase(a,'停用渠道')
    const visible=async(headers:Record<string,string>)=>{
      const response=await fetch(`${backend}/v1/models`,{headers,redirect:'error'})
      if (response.status===503) return []
      expect(response.status).toBe(200)
      return (await response.json()).data.map((m:{id:string})=>m.id)
    }
    expect(await visible(keyA)).toEqual([])
    expect(await visible(keyB)).toEqual([model])
    await login(platform,'platform')
    const row=platform.getByRole('article').filter({hasText:'exercise-b'})
    await row.getByText('采购许可').click()
    const drawer=platform.getByRole('dialog')
    await expect(drawer.getByText('许可有效')).toBeVisible()
    await expect(drawer.getByText(/凭据版本|本机测试用途|订购规格|余额|成本/)).toHaveCount(0)
    expect((await platform.request.get('/api/admin/catalog')).status()).toBe(403)
  } finally {
    await Promise.all([b,customerA,customerB,platform].map(p=>p.close()))
  }
})

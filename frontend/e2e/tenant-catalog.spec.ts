import { randomBytes } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'
import { backend } from './local'

import { login, model, picture, purchase, publish, invite, issue } from './tenant-helpers'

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
  await publish(page, sale)
  const dialog=page.getByRole('dialog')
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
  return invite(page, `test-member-${side}`)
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
  const plaintext=await issue(page)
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

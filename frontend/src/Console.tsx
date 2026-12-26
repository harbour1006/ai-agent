import { useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { Alert, Button, Empty, Tag } from 'antd'
import { ArrowRightOutlined, ReloadOutlined } from '@ant-design/icons'
import { useQueryClient } from '@tanstack/react-query'
import { hasReports, type User } from './api'
import { Session, useRead, type Balance, type Model, type Summary } from './consoleApi'
import { Cash, KeyPicker, Read } from './ConsoleUI'
import ConsoleKeys, {type KeySummary} from './ConsoleKeys'
import { History, UsageRows } from './ConsoleUsage'
import { Funds, Orders } from './ConsoleFunds'
import s from './Console.module.css'

function Home({data, financial}: {data: Summary; financial?: boolean}) {
  const empty = data.available?.startsWith('-') || /^0(?:\.0+)?$/.test(data.available)
  return <>
    <Cash data={data} />
    <section className={s.tiles}>
      {[
        ['今日已记录请求', data.today.requests, 'usage', '按发起日查看用量'],
        ['今日净消费（元）', data.today.net_consumption, 'funds', '按入账日查看流水'],
        ['有效 Key', data.max_keys === null ? data.active_keys : `${data.active_keys} / ${data.max_keys}`, 'api-keys', data.self_service ? '自助管理已开启' : '由租户管理员管理'],
        ['可见模型', data.model_count ?? '暂不可用', 'models', '查看授权与售价'],
      ].map(([label, value, path, hint]) => <Link key={label} to={`/console/${path}`}>{label}<strong>{value}</strong><small>{hint} <ArrowRightOutlined /></small></Link>)}
    </section>
    <section className={s.card}>
      <div className={s.row}><h2>接入准备</h2><Link to="/console/guide">接入指引</Link><Link to="/console/orders">订单与充值</Link></div>
      {!data.active_keys && <p>暂无有效 Key。{data.self_service ? <Link to="/console/api-keys">创建 Key</Link> : financial ? '请联系租户管理员签发。' : '请联系平台管理员签发。'}</p>}
      {empty && <p>可用余额不足。{data.mock_enabled ? <Link to="/console/orders">前往模拟充值</Link> : '在线充值暂未开放，请联系平台。'}</p>}
      {!data.model_count && <p>{data.model_count === 0 ? '暂无模型，请联系租户管理员确认授权。' : '模型暂不可用，请稍后刷新。'}</p>}
      {!!data.active_keys && !empty && !!data.model_count && <p>调用前请在模型页按 Key 核对可用范围。实际调用还受账户余额、请求速率与并发上限约束。</p>}
    </section>
    <section className={s.card}>
      <div className={s.row}><h2>近期调用</h2><Link to="/console/usage">全部用量</Link></div>
      {data.recent.length ? <UsageRows items={data.recent} /> : <Empty description="暂无调用记录" image={Empty.PRESENTED_IMAGE_SIMPLE} />}
    </section>
  </>
}

function Models() {
  const [key, setKey] = useState('')
  const query = useRead<{items: Model[]}>(`models${key ? `?key_id=${encodeURIComponent(key)}` : ''}`)
  return <section className={s.card}>
    <div className={s.filters}><KeyPicker active change={setKey} /></div>
    <p>{key ? '仅显示所选 Key 的权限。' : '汇总各有效 Key 可调用和客户已获授权的模型，不代表每把 Key 都能调用。'} 单价：元 / 百万 token。</p>
    <Read query={query}>{({items}) => !items.length ? <Empty description="暂无模型，请联系租户管理员确认授权。" /> : <div className={s.scroll}>
      <table><thead><tr>{['对外模型 ID','使用状态','输入未命中','缓存命中','输出','默认输出上限'].map(x => <th key={x}>{x}</th>)}</tr></thead>
        <tbody>{items.map(m => <tr key={m.id}><td>{m.id}</td><td><Tag color={m.callable ? 'green' : 'blue'}>
          {m.callable ? key ? '此 Key 可调用' : '已有有效 Key 可调用' : m.grantable ? '已授权可申请，尚无 Key' : '当前不可调用'}</Tag></td>
          {m.sale.map((price, i) => <td key={i}>{price}</td>)}<td>{m.default_max_tokens}</td></tr>)}</tbody>
      </table>
    </div>}</Read>
  </section>
}

function Example({title, text}: {title: string; text: string}) {
  const [notice, setNotice] = useState('')
  async function copy() {
    try { await navigator.clipboard.writeText(text); setNotice('已复制') }
    catch { setNotice('请手动复制') }
  }
  return <section className={s.card}><div className={s.row}><h2>{title}</h2><Button onClick={copy}>复制示例</Button><small role="status">{notice}</small></div>
    <pre>{text}</pre></section>
}
function Guide() {
  const guide = useRead<{base_url: string | null}>('guide')
  const models = useRead<{items: Model[]}>('models')
  const model = models.data?.items.find(m => m.callable)?.id ?? models.data?.items[0]?.id ?? '<MODEL_ID>'
  return <Read query={guide}>{({base_url}) => {
    const base = base_url?.replace(/\/$/, '') || '<BASE_URL>'
    const auth = "-H 'Authorization: Bearer <API_KEY>'"
    return <>
      <section className={s.card}><h2>Base URL</h2>{base_url ? <code>{base}</code> : <Alert type="info" message="网关地址尚未配置，请向平台获取 Base URL（含 /v1）。" />}
        <p>在安全的服务端环境替换占位符。请勿在浏览器、公开代码或日志中保存 Key。先列出当前 Key 的可用模型，再将示例中的 model 换为返回的模型 ID。</p>
      </section>
      <Example title="GET /v1/models" text={`curl '${base}/models' ${auth}`} />
      {[false, true].map(stream => {
        const body = JSON.stringify({model, messages: [{role:'user', content:'<MESSAGE>'}], stream}, null, 2).replaceAll("'", '\\u0027')
        return <Example key={String(stream)} title={`POST /v1/chat/completions · ${stream ? '流式' : '非流式'}`}
          text={`curl ${stream ? '-N ' : ''}'${base}/chat/completions' \\\n  ${auth} \\\n  -H 'Content-Type: application/json' \\\n  -d '${body}'`} />
      })}
      <section className={s.card}><h2>常见问题</h2>
        <p>401 检查 Key 与 Bearer 格式；402 核对可用余额及输出上限；403 联系平台确认授权。</p>
        <p>404 核对路径及模型 ID；429 降低调用频率和并发；503 服务暂不可用，请稍后再试。已收到流式输出时不要自动重试。</p>
      </section>
    </>
  }}</Read>
}

const pages: Record<string,string> = {'/console':'客户工作区', '/console/exercise-account':'测试账户', '/console/models':'模型与售价', '/console/api-keys':'API Key 管理', '/console/usage':'用量与消费', '/console/funds':'资金流水', '/console/orders':'订单与充值', '/console/guide':'接入指引'}
function EnterpriseKeys() {
  const query = useRead<KeySummary & {allowed_models: string[]; confirmed?: boolean}>('key-summary')
  return <Read query={query}>{data => <ConsoleKeys data={data} financial directory grants={data.allowed_models ?? []} />}</Read>
}

function Content({user}: {user: User}) {
  const {pathname} = useLocation()
  const client = useQueryClient()
  const tenantKeys = !!user.directory_open && !!user.funds_open && pathname === '/console/api-keys'
  const overview = useRead<Summary>('overview', !tenantKeys && ['/console', '/console/orders', '/console/api-keys'].includes(pathname))
  return <div className={s.stack}>
    <div className={s.row}><div><h1>{pages[pathname]}</h1><p>{user.customer_name || user.customer_id} · 北京时间</p></div>
      <Button icon={<ReloadOutlined />} onClick={() => void client.invalidateQueries({queryKey: ['console']})}>刷新</Button></div>
    {user.funds_open && <Alert type="info" showIcon message="仅限本机隔离模拟。企业余额由本企业所有账号共享，不涉及真实收款。" />}
    {tenantKeys ? <EnterpriseKeys />
      : pathname === '/console/models' ? <Models /> : pathname === '/console/guide' ? <Guide /> : pathname === '/console/usage' ? <History />
      : pathname === '/console/funds' ? <Funds /> : <Read query={overview}>{data => data.customer_id !== user.customer_id ? <Alert type="warning" message="登录身份已变化，请重新登录。" />
        : pathname === '/console/orders' ? <Orders data={data} /> : pathname === '/console/api-keys' ? <ConsoleKeys data={data} /> : <Home data={data} financial={user.funds_open} />}</Read>}
  </div>
}
type Exercise = {
  balance: string; reserved: string; available: string
  items: {request_id: string; model: string; charged_micro: number; outcome: string}[]
}

function ExerciseAccount() {
  const query = useRead<Exercise>('exercise-account')
  return <Read query={query}>{account => <>
    <section className={s.card}>
      <h2>本企业测试余额</h2>
      <p>仅核验假上游计价，不能充值、提现或抵扣实际消费。</p>
      <div className={s.row}>
        <span>测试余额：{account.balance} 元</span>
        <span>测试冻结：{account.reserved} 元</span>
        <span>测试可用：{account.available} 元</span>
      </div>
    </section>
    <section className={s.card}>
      <h2>测试请求</h2>
      {account.items.length ? account.items.map(item => <article key={item.request_id} className={s.record}>
        <div className={s.row}><strong>{item.model}</strong><span>实扣 {item.charged_micro} 微元</span></div>
        <small>请求 ID：{item.request_id}</small><p>结果：{item.outcome}</p>
      </article>) : <Empty description="暂无测试请求" image={Empty.PRESENTED_IMAGE_SIMPLE} />}
    </section>
  </>}</Read>
}

function Enterprise({user}: {user: User}) {
  const {pathname} = useLocation()
  const client = useQueryClient()
  const directory = user.directory_open === true
  const financial = user.funds_open === true
  const cash = useRead<Balance & Pick<Summary,'mock_enabled'>>('balance', financial && (pathname === '/console' || pathname === '/console/orders'))
  const query = useRead<KeySummary & {allowed_models: string[]; confirmed?: boolean}>('key-summary',
    pathname === '/console' || pathname === '/console/api-keys')
  return <div className={s.stack}>
    <div className={s.row}><div><h1>{pages[pathname]}</h1><p>{user.customer_name || user.customer_id}</p></div>
      <Button icon={<ReloadOutlined />} onClick={() => void client.invalidateQueries({queryKey: ['console']})}>刷新</Button></div>
    <Alert type="info" showIcon message={financial ? '企业余额由本企业账号共享，仅限本机模拟，不涉及真实收款。' : directory ? '仅限本机假上游演练。旧演练 Key 不可调用，正式资金和订单未开放。' : '演练 Key 仅验证授权，暂不可调用。资金、订单和用量尚未开放。'} />
    {financial && pathname === '/console' && <Read query={cash}>{value => <>
      <Cash data={value} />
      <div className={s.row}><Link to="/console/funds">查看资金流水</Link><Link to="/console/orders">订单与充值</Link></div>
    </>}</Read>}
    {financial && pathname === '/console/funds' ? <Funds />
      : financial && pathname === '/console/orders' ? <Read query={cash}>{value => <>
          <Cash data={value} />
          <Orders data={{name: user.customer_name || user.customer_id || '', mock_enabled:value.mock_enabled}} />
        </>}</Read>
      : !financial && directory && pathname === '/console/exercise-account' ? <ExerciseAccount />
      : (directory || user.business_open) && pathname === '/console/models' ? <Models />
      : <Read query={query}>{data => pathname === '/console/api-keys'
        ? <ConsoleKeys data={data} directory={directory} financial={financial && directory} grants={user.business_open ? undefined : data.allowed_models ?? []} />
        : <section className={s.card}><h2>企业授权</h2>
          <p>企业 ID：{user.customer_id}</p>
          <p>同企业账号共享 Key 和限额。当前有效 Key {data.active_keys} 把，自助管理已{data.self_service ? '开启' : '关闭'}。</p>
          {financial && directory && <p>{data.confirmed ? '企业策略已复核' : '企业策略待复核，请联系租户管理员。'}</p>}
          {!financial && directory && <p>{data.confirmed ? '测试策略已复核' : '测试策略待复核，请联系租户管理员。'}</p>}
          <div className={s.row}><Link to="/console/api-keys">查看企业 Key</Link>
            {(directory || user.business_open) && <Link to="/console/models">核对模型与售价</Link>}
            {!financial && directory && <Link to="/console/exercise-account">核对测试扣费</Link>}
          </div>
        </section>}
      </Read>}
  </div>
}

export default function Console({user}: {user: User}) {
  return user.role === 'customer' ? <Session.Provider value={user}>
    {(user.enterprise_open || user.business_open) && !hasReports(user) ? <Enterprise user={user} /> : <Content user={user} />}
  </Session.Provider> : null
}

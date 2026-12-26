import { useState } from 'react'
import { Alert, Button, Input, Modal, Tabs, Tag } from 'antd'
import { Link, useSearchParams } from 'react-router-dom'
import { base, useRead, useSubmit, type Balance, type Summary } from './consoleApi'
import { Cash, Choice, Field, List, Read } from './ConsoleUI'
import { instant, time, uuidPattern } from './insightUi'
import s from './Console.module.css'

const types = {credit:'人工入账',debit:'人工扣减',charge:'消费',topup:'充值入账',reversal:'冲正'}
const holds = {held:'冻结中',settled:'已结算',released:'已释放'}
const statuses = {pending:'待支付',paid:'已支付',closed:'已关闭'}
type Entry = {
  id: string; amount: string; entry_type: keyof typeof types; balance_after: string; created_at: string
  request_id: string | null; order_id: string | null; reverses_entry_id: string | null; reversed_by: string | null
}
type Hold = {request_id: string; amount: string; status: keyof typeof holds; created_at: string; closed_at: string | null}
type Order = {
  id: string; amount: string; status: keyof typeof statuses; created_at: string; expires_at: string; closed_at: string | null
  paid_at: string | null; credited_at: string | null; entry_id: string | null; reversed_by: string | null; consistent: boolean
}
function EntryRow({entry: e, open}: {entry: Entry; open: (id: string) => void}) {
  const related = (id: string) => <Button type="link" className={s.id} onClick={() => open(id)}>{id}</Button>
  return <article className={s.record}>
    <div className={s.row}><strong>{types[e.entry_type]} · {e.amount.startsWith('-') ? '支出' : '收入'} {e.amount} 元</strong>
      <span>记账后余额 {e.balance_after} 元</span><small>{time(e.created_at)}</small></div>
    <div>流水 ID：{related(e.id)}</div>
    {e.request_id && <p>网关请求 ID：{e.request_id}</p>}
    {e.order_id && <p>订单 ID：{e.order_id}</p>}
    {e.reverses_entry_id && <div>原流水：{related(e.reverses_entry_id)}</div>}
    {e.reversed_by && <div>已冲正：{related(e.reversed_by)}</div>}
  </article>
}
function EntryDetail({id, select}: {id: string; select: (id: string) => void}) {
  const query = useRead<Entry>(`ledger/${id}`)
  return <Modal open title="流水详情" onCancel={() => select('')} footer={<Button onClick={() => select('')}>关闭</Button>}>
    <Read query={query}>{entry => <EntryRow entry={entry} open={select} />}</Read>
  </Modal>
}
export function Funds() {
  const balance = useRead<Balance>('balance')
  const [params] = useSearchParams()
  const request = params.get('request_id') ?? ''
  const requestId = /^[a-z0-9_-]{1,64}$/i.test(request) ? request : ''
  const entry = params.get('entry_id') ?? ''
  const [id, setId] = useState(uuidPattern.test(entry) ? entry : '')
  return <>
    <Read query={balance}>{data => <Cash data={data} />}</Read>
    <Tabs items={[
      {key:'ledger', label:'账户流水', children:<List<Entry> resource="ledger" initial={requestId ? {request_id: requestId} : {}} fields={<>
        <Choice name="entry_type" label="流水类型" options={types} /><Field name="entry_id" label="流水 ID" />
        <Field name="request_id" label="网关请求 ID" value={requestId} /><Field name="order_id" label="订单 ID" />
      </>}>{items => items.map(e => <EntryRow key={e.id} entry={e} open={setId} />)}</List>},
      {key:'holds', label:'冻结记录', children:<div className={s.stack}>
        <p>已结算不一定产生扣费。选择“冻结中”查看所有当前冻结，不受日期限制。</p>
        <List<Hold> resource="holds" fields={<><Choice name="status" label="冻结状态" options={holds} /><Field name="request_id" label="网关请求 ID" /></>}>
          {items => items.map(h => <article className={s.record} key={h.request_id}>
            <strong>{holds[h.status]} · {h.amount} 元</strong><p>网关请求 ID：{h.request_id}</p>
            <small>创建 {time(h.created_at)} · 结束 {time(h.closed_at)}</small>
          </article>)}
        </List>
      </div>},
    ]} />
    {id && <EntryDetail id={id} select={setId} />}
  </>
}

function Topup({name, done}: {name: string; done: (id: string) => void}) {
  const [value, setValue] = useState('')
  const [confirm, setConfirm] = useState(false)
  const {submit, busy, error} = useSubmit()
  const valid = /^(?:[1-9]\d{0,3}|[1-4]\d{4})(?:\.\d{1,2})?$|^50000(?:\.00?)?$/.test(value)
  return <section className={s.card}>
    <div className={s.row}><h2>本机模拟充值</h2><Input className={s.amount} inputMode="decimal" placeholder="1～50000 元" aria-label="充值金额" value={value} onChange={e => setValue(e.target.value)} />
      <Button type="primary" disabled={!valid} onClick={() => setConfirm(true)}>创建模拟订单</Button></div>
    <p>仅限本机演示，不会真实扣款。金额为 1～50000 元，最多两位小数。支付后请返回刷新核对入账。</p>
    {confirm && <Modal open title="确认模拟充值" onCancel={() => setConfirm(false)} maskClosable={false} keyboard={!busy} closable={!busy}
      okText="确认下单" cancelText="取消" confirmLoading={busy} cancelButtonProps={{disabled: busy}}
      onOk={() => void submit<{id: string}>(base + 'orders', {amount: value, confirmed: true}, result => { setConfirm(false); setValue(''); done(result.id) })}>
      <div className={s.stack}><strong>{name} · {value} 元</strong><p>模拟环境，仅创建待支付订单，不产生真实交易。</p>
        {error && <Alert type="warning" message={error} />}</div>
    </Modal>}
  </section>
}
function Payment({id}: {id: string}) {
  const {submit, busy, error} = useSubmit()
  const [invalid, setInvalid] = useState(false)
  function checkout() {
    void submit<{payment_url: string}>(`${base}orders/${id}/checkout`, {confirmed: true}, result => {
      const url = new URL(result.payment_url)
      if (url.protocol !== 'http:' || url.hostname !== '127.0.0.1' || !url.port || url.username || url.password || url.search || !url.hash || url.pathname !== `/mock/checkout/${id}`) {
        setInvalid(true); return
      }
      window.location.assign(url.href)
    })
  }
  return <><Button type="primary" loading={busy} onClick={checkout}>前往模拟收银台</Button>
    {(invalid || error) && <Alert type="warning" message={invalid ? '收银台地址不可用' : error} />}</>
}
function OrderRow({order: o, open}: {order: Order; open?: () => void}) {
  return <article className={s.record}>
    <div className={s.row}><strong>{o.amount} 元</strong><Tag>{statuses[o.status]}</Tag>
      <Tag>{o.entry_id ? '已入账' : '未入账'}</Tag>{o.reversed_by && <Tag>入账已冲正</Tag>}
      {(!o.consistent || (o.status === 'paid' && !o.entry_id)) && <Tag color="orange">状态待核对</Tag>}
      {open && <Button onClick={open}>订单详情</Button>}</div>
    <p>订单 ID：{o.id}</p><small>创建 {time(o.created_at)} · 支付 {time(o.paid_at)} · 入账 {time(o.credited_at)}</small>
    {!open && <>
      <p>到期 {time(o.expires_at)} · 关闭 {time(o.closed_at)}</p>
      {o.entry_id && <Link to={`/console/funds?entry_id=${o.entry_id}`}>入账流水：{o.entry_id}</Link>}
      {o.reversed_by && <Link to={`/console/funds?entry_id=${o.reversed_by}`}>冲正流水：{o.reversed_by}</Link>}
      {o.status === 'pending' && instant(o.expires_at).getTime() > Date.now() && <Payment id={o.id} />}
    </>}
  </article>
}
function OrderDetail({id, close}: {id: string; close: () => void}) {
  const query = useRead<Order>(`orders/${id}`)
  return <Modal open title="模拟订单详情" onCancel={close} footer={<Button onClick={close}>关闭</Button>}>
    <Read query={query}>{order => <OrderRow order={order} />}</Read>
  </Modal>
}
export function Orders({data}: {data: Pick<Summary,'name'|'mock_enabled'>}) {
  const [id, setId] = useState('')
  if (!data.mock_enabled) return <Alert type="info" showIcon message="在线充值暂未开放，请联系平台" />
  return <>
    <Topup name={data.name} done={setId} />
    <List<Order> resource="orders" fields={<><Choice name="status" label="订单状态" options={statuses} /><Field name="order_id" label="订单 ID" /></>}>
      {items => items.map(o => <OrderRow key={o.id} order={o} open={() => setId(o.id)} />)}
    </List>
    {id && <OrderDetail id={id} close={() => setId('')} />}
  </>
}

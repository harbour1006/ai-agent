import { useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Alert, Button, Empty, Input, Pagination, Spin, Tabs, Tag } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError, type User } from './api'
import { Adjustment, signed, types, type Entry, type Account, type Action, type Receipt } from './Adjustment'
import s from './Funds.module.css'

const admin = '/api/admin/'
const funds = '/admin/funds'
const orders = '/admin/orders'
const accountUrl = (id:string) => `${funds}?customer_id=${encodeURIComponent(id)}`
const entryUrl = (cid:string,id:string) => `${accountUrl(cid)}&entry_id=${encodeURIComponent(id)}`
const orderUrl = (id:string) => `${orders}?order_id=${encodeURIComponent(id)}`
const statuses = {pending:'待支付',paid:'已支付',closed:'已关闭'}
const holds = {held:'冻结中',settled:'已结算',released:'已释放'}
const accounts = {active:'启用',disabled:'停用'}
const outcomes:Record<string,string> = {credited:'已入账',duplicate:'重复通知',invalid_signature:'验签失败',unknown_order:'未知订单'}
type Hold = {request_id:string;customer_id:string;amount:string;status:keyof typeof holds;created_at:string;closed_at:string|null;recovery:string|null}
type Order = {id:string;customer_id:string;amount:string;currency:string;channel:string;status:keyof typeof statuses;created_at:string;
  closed_at:string|null;expires_at:string;paid_at:string|null;credited_at:string|null;entry_id:string|null;reversed_by:string|null;consistent:boolean;transaction_id?:string}
type Callback = {id:string;received_at:string;order_id:string|null;verified:boolean;result:string;event_id:string|null;transaction_id:string|null}
type Page<T> = {items:T[];total:number;page:number;page_size:number;mock_enabled:boolean}
type Resource = 'funds'|'ledger'|'holds'|'orders'|'payment-callbacks'
const time = (utc:string|null|number) => {
  if (!utc) return '—'
  const date = new Date(typeof utc==='string' && !/(?:Z|[+-]\d\d:\d\d)$/i.test(utc) ? `${utc}Z` : utc)
  return date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})
}
function useRead<T>(path:string,enabled=true) {
  return useQuery({queryKey:['operations','funds',path],queryFn:()=>api<T>(admin+path),enabled,retry:false,gcTime:0})
}
function Failure({error,retry}:{error:unknown;retry:()=>void}) {
  const status = error instanceof ApiError ? error.status : 0
  const text = status===403 ? '无访问权限' : status===404 ? '记录不存在或服务未开放' : status===400 ? '查询条件无效，请核对标识及日期' : '读取失败，请稍后重试'
  return <Alert showIcon type="error" message={text} action={<Button onClick={retry}>重试</Button>} />
}
function Status({value}:{value:string}) {
  return <Tag color={value==='active' ? 'green' : 'default'}>{value==='active' ? '启用' : '已停用'}</Tag>
}
function Amounts({row}:{row:Account}) {
  return <dl className={s.amounts}>{([['余额',row.balance],['冻结',row.reserved],['可用余额',row.available]] as const).map(([title,value])=>
    <div key={title}><dt>{title}</dt><dd className={value?.startsWith('-') ? s.negative : ''}>{value ?? '未知'}</dd></div>)}</dl>
}
function choice(name:string,title:string,options:Record<string,string>) {
  return <select aria-label={title} name={name} defaultValue=""><option value="">全部{title}</option>
    {Object.entries(options).map(([key,value])=><option key={key} value={key}>{value}</option>)}
  </select>
}
const dates = {ledger:'记账',holds:'创建',orders:'创建','payment-callbacks':'接收'}
function List<T>({resource,params={},row,allowRequest=false}:{resource:Resource;allowRequest?:boolean;params?:Record<string,string>;row:(item:T)=>ReactNode}) {
  const [page,setPage] = useState(1)
  const [filters,setFilters] = useState<Record<string,string>>({})
  const [invalid,setInvalid] = useState(false)
  const query = new URLSearchParams({...filters,...params,page:String(page),page_size:'20'})
  const list = useRead<Page<T>>(`${resource}?${query}`)
  const history = resource!=='funds'
  const callbacks = resource==='payment-callbacks'
  const exact = query.has('order_id') || query.has('request_id') || query.has('entry_id') || query.get('status')==='held'
  function reset(values:Record<string,string>) {
    setInvalid(false); setFilters(values); setPage(1)
    if (page===1 && JSON.stringify(filters)===JSON.stringify(values)) void list.refetch()
  }
  return <section className={s.panel}>
    <form className={s.filters} onReset={()=>reset({})} onSubmit={e=>{
      e.preventDefault()
      const values:Record<string,string>={}
      new FormData(e.currentTarget).forEach((value,key)=>{ if(String(value).trim()) values[key]=String(value).trim() })
      const {date_from:a,date_to:b}=values
      if ((a || b) && (!a || !b || a>b || Date.parse(b)-Date.parse(a)>=90*86400000)) { setInvalid(true); return }
      reset(values)
    }}>
      {!history && <><Input name="q" aria-label="客户名称或 ID" placeholder="客户名称或 ID" maxLength={200} />{choice('status','客户状态',accounts)}</>}
      {history && !callbacks && !params.customer_id && <Input name="customer_id" aria-label="客户 ID" placeholder="客户 ID" />}
      {resource==='ledger' && <>{choice('entry_type','流水类型',types)}<Input name="entry_id" aria-label="流水 ID" placeholder="流水 ID" /></>}
      {allowRequest && (resource==='ledger' || resource==='holds') && <Input name="request_id" aria-label="内部请求 ID" placeholder="内部请求 ID" />}
      {resource==='holds' && choice('status','冻结状态',holds)}
      {resource==='orders' && choice('status','订单状态',statuses)}
      {(resource==='ledger' || resource==='orders' || (callbacks && !params.order_id && !params.unlinked)) && <Input name="order_id" aria-label="订单 ID" placeholder="订单 ID" />}
      {history && <><input type="date" name="date_from" aria-label="开始日期" /><input type="date" name="date_to" aria-label="结束日期" /></>}
      <Button htmlType="submit" type="primary" loading={list.isFetching}>查询</Button><Button htmlType="reset">重置</Button>
    </form>
    {invalid && <Alert type="warning" message="请同时填写开始与结束日期，按时间顺序最多查询 90 天。" />}
    <small>{history && `按${dates[resource]}时间 · ${filters.date_from ? `${filters.date_from} 至 ${filters.date_to}` : exact ? '跨日期查询' : '默认近 7 日'} · `}
      {list.isSuccess && `共 ${list.data.total} 条 · 刷新于 ${time(list.dataUpdatedAt)}`}</small>
    {list.isError ? <Failure error={list.error} retry={list.refetch} /> : !list.data ? <Spin /> : <>
      {!list.data.items.length && <Empty description="暂无匹配记录" />}
      {list.data.items.map(row)}
      <Pagination current={list.data.page} pageSize={list.data.page_size} total={list.data.total} onChange={setPage} hideOnSinglePage showSizeChanger={false} />
    </>}
  </section>
}

function Ledger({entry:e,finance,mock,reverse,detail=false}:{entry:Entry;finance:boolean;mock:boolean;reverse?:(entry:Entry)=>void;detail?:boolean}) {
  const link=(id:string)=>entryUrl(e.customer_id,id)
  const reversible = e.entry_type!=='reversal' && !e.reversed_by && (e.entry_type!=='topup' || mock)
  return <article className={s.record}>
    <div className={s.line}><strong>{types[e.entry_type]}</strong><strong className={e.amount.startsWith('-') ? s.negative : s.delta}>{signed(e.amount)}</strong>
      <span>记账后余额 {e.balance_after}</span><small>{time(e.created_at)}</small>
      {finance && reverse && reversible && <Button onClick={()=>reverse(e)}>全额冲正</Button>}
    </div>
    <div>流水 ID：{detail ? e.id : <Link to={link(e.id)}>{e.id}</Link>}</div>
    {!reverse && !detail && <Link to={accountUrl(e.customer_id)}>客户：{e.customer_id}</Link>}
    {finance && e.request_id && <div>内部请求 ID：{e.request_id}</div>}
    {e.order_id && <div>订单：{mock ? <Link to={orderUrl(e.order_id)}>{e.order_id}</Link> : e.order_id}</div>}
    {e.reverses_entry_id && <div>原流水：<Link to={link(e.reverses_entry_id)}>{e.reverses_entry_id}</Link></div>}
    {e.reversed_by && <div>已冲正：<Link to={link(e.reversed_by)}>{e.reversed_by}</Link></div>}
    {finance && <small>原因：{e.reason || '—'} · 操作人：{e.operator || '未知'} · 来源：{!e.source || e.source==='unknown' ? '未知' : e.source}</small>}
  </article>
}
function HoldRow({item:h,finance}:{item:Hold;finance:boolean}) {
  return <article className={s.record}>
    <div className={s.line}><strong>{holds[h.status]}</strong><b>{h.amount}</b>{finance && h.status==='held' && <Tag color="orange">{h.recovery==='pending' ? '待重放' : '恢复状态未知'}</Tag>}</div>
    {finance && h.request_id && <div>内部请求 ID：{h.request_id}</div>}<Link to={accountUrl(h.customer_id)}>客户：{h.customer_id}</Link>
    <small>创建 {time(h.created_at)} · 关闭 {time(h.closed_at)}</small>
  </article>
}
function Wallet({id,entryId,finance}:{id:string;entryId:string;finance:boolean}) {
  const client=useQueryClient()
  const wallet=useRead<Account>(`funds/${encodeURIComponent(id)}`)
  const entry=useRead<Entry>(`ledger/${encodeURIComponent(entryId)}`,!!entryId)
  const [target,setTarget]=useState<Action>()
  const [receipt,setReceipt]=useState<Receipt>()
  function done(result:Receipt) {
    setReceipt(result); setTarget(undefined)
    void client.invalidateQueries({queryKey:['operations']})
  }
  const account=wallet.data
  if (wallet.isError) return <Failure error={wallet.error} retry={wallet.refetch} />
  if (!account) return <Spin />
  const writable=finance && account.consistent===true && account.balance!==null && account.available!==null && account.reserved!==null
  const reverse=writable ? (original:Entry)=>setTarget({action:'reverse',original}) : undefined
  const render=(e:Entry,detail=false)=><Ledger key={e.id} entry={e} finance={finance} mock={account.mock_enabled} reverse={reverse} detail={detail}/>
  return <>
    <div className={s.line}><Link to={funds}>返回资金列表</Link><Link to={`/admin/customers/${id}`}>客户详情</Link></div>
    <section className={s.panel}>
      <div className={s.line}><h2>{account.name}</h2><Status value={account.status}/><small>查询时间 {time(account.checked_at)}</small>
        {writable && <div className={s.end}><Button type="primary" onClick={()=>setTarget({action:'credit'})}>人工入账</Button>
          <Button onClick={()=>setTarget({action:'debit'})}>人工扣减</Button></div>}
      </div>
      <small>客户 ID：{account.customer_id}</small>
      <Amounts row={account}/>
      {account.status==='disabled' && <Alert type="warning" showIcon message="客户已停用，调账不会恢复调用权限。" />}
      {account.consistent===true ? <small>账实一致 · 当前冻结包含全部冻结中记录，不受下方日期及分页限制。</small> :
        <Alert type="error" showIcon message={account.balance===null ? '资金账户缺失，暂停调账。' : account.consistent===false ? '账实存在差异，请核查。已暂停网页调账。' : '一致性核验未完成，暂停调账。'} />}
    </section>
    {receipt && <Alert showIcon type="success" closable onClose={()=>setReceipt(undefined)} message={receipt.replayed ? '已核实原记账结果，未重复记账。' : '记账成功'}
      description={<div>回执：<Link to={entryUrl(id,receipt.entry.id)}>{receipt.entry.id}</Link> · {signed(receipt.entry.amount)} 元 · 记账后余额 {receipt.entry.balance_after} 元</div>}/>}
    {entryId ? <section className={s.panel}><Link to={accountUrl(id)}>返回账户流水</Link>
      {entry.isError ? <Failure error={entry.error} retry={entry.refetch}/> : !entry.data ? <Spin/> : entry.data.customer_id!==id ? <Alert type="error" message="该流水不属于当前客户。"/> : render(entry.data,true)}
    </section> : <History finance={finance} mock={account.mock_enabled} id={id} render={render}/>}
    {target && writable && <Adjustment account={account} target={target} close={()=>setTarget(undefined)} success={done}/>}
  </>
}
function History({finance,mock,id,render}:{finance:boolean;mock:boolean;id?:string;render?:(entry:Entry)=>ReactNode}) {
  const params=id ? {customer_id:id} : undefined
  return <Tabs items={[
    ...(!id ? [{key:'funds',label:'客户账户',children:<List<Account> resource="funds" row={a=><article key={a.customer_id} className={s.record}>
      <div className={s.line}><Link to={accountUrl(a.customer_id)}><strong>{a.name}</strong></Link><Status value={a.status}/><small>{a.customer_id}</small></div>
      <Amounts row={a}/>{a.balance===null && <Alert type="warning" message="账户缺失，请核查"/>}
    </article>}/>}]:[]),
    {key:'ledger',label:'资金流水',children:<List<Entry> resource="ledger" allowRequest={finance} params={params} row={render ?? (e=><Ledger key={e.id} entry={e} finance={finance} mock={mock}/>)} />},
    {key:'holds',label:'冻结记录',children:<><small>已结算不一定产生扣费；选择冻结中且不填日期可查询全部当前冻结。</small>
      <List<Hold> resource="holds" allowRequest={finance} params={params} row={h=><HoldRow key={h.request_id || `${h.customer_id}:${h.created_at}`} item={h} finance={finance}/>}/></>},
  ]}/>
}

function OrderRow({order:o,finance,detail=false}:{order:Order;finance:boolean;detail?:boolean}) {
  return <article className={s.record}>
    <div className={s.line}><strong>{o.amount} {o.currency}</strong><Tag color={o.status==='paid' ? 'green' : 'default'}>{statuses[o.status]}</Tag>
      <Tag>{o.entry_id ? '已入账' : '未入账'}</Tag>{o.reversed_by && <Tag color="orange">入账已冲正</Tag>}<small>创建 {time(o.created_at)}</small></div>
    <div>订单 ID：{detail ? o.id : <Link to={orderUrl(o.id)}>{o.id}</Link>}</div>
    <Link to={accountUrl(o.customer_id)}>客户：{o.customer_id}</Link>
    {detail && <><div>模拟渠道：{o.channel} {finance && o.transaction_id && ` · 交易号 ${o.transaction_id}`}</div>
      <small>到期 {time(o.expires_at)} · 关闭 {time(o.closed_at)}<br/>支付 {time(o.paid_at)} · 入账 {time(o.credited_at)}</small>
      {o.entry_id && <div>充值流水：<Link to={entryUrl(o.customer_id,o.entry_id)}>{o.entry_id}</Link></div>}
      {o.reversed_by && <div>冲正流水：<Link to={entryUrl(o.customer_id,o.reversed_by)}>{o.reversed_by}</Link></div>}
    </>}
    {!o.consistent && <Alert showIcon type="warning" message="支付与流水记录不符，请核查。" />}
  </article>
}
function callbacks(params?:Record<string,string>) {
  return <List<Callback> resource="payment-callbacks" params={params} row={c=><article key={c.id} className={s.record}>
    <div className={s.line}><strong>{time(c.received_at)}</strong><Tag color={c.verified ? 'green':'red'}>{c.verified ? '验签通过':'验签失败'}</Tag>{outcomes[c.result] ?? c.result}</div>
    {c.order_id ? <><Link to={orderUrl(c.order_id)}>订单：{c.order_id}</Link><small>事件 {c.event_id || '—'} · 交易 {c.transaction_id || '—'}</small></> : '未关联订单'}
  </article>}/>
}
function Orders({id,finance,legacy}:{id:string;finance:boolean;legacy:boolean}) {
  const order=useRead<Order>(`orders/${encodeURIComponent(id)}`,!!id)
  if (id) return <>
    <Link to={orders}>返回订单列表</Link>
    {order.isError ? <Failure error={order.error} retry={order.refetch}/> : !order.data ? <Spin/> : <>
      <section className={s.panel}><h2>订单详情</h2><OrderRow order={order.data} finance={finance} detail/></section>
      {finance && <><h2>通知时间线</h2><small>重复通知不等于重复到账。</small>{callbacks({order_id:id})}</>}
    </>}
  </>
  return <Tabs items={[
    {key:'orders',label:'订单列表',children:<List<Order> resource="orders" row={o=><OrderRow key={o.id} order={o} finance={finance}/>}/>},
    ...(finance ? [{key:'notifications',label:'支付通知',children:callbacks()}]:[]),
    ...(finance && legacy ? [{key:'unlinked',label:'未关联通知',children:callbacks({unlinked:'true'})}]:[]),
  ]}/>
}
export default function Funds({user,orders:showOrders}:{user:User;orders:boolean}) {
  const client=useQueryClient()
  const [params]=useSearchParams()
  const id=params.get(showOrders?'order_id':'customer_id') || ''
  const entry=params.get('entry_id') || ''
  const finance=user.role==='super_admin' || user.role==='finance'
  const env=useRead<Page<Account>>('funds?page=1&page_size=1',user.role!=='customer')
  if(user.role==='customer') return <Alert type="error" message="无访问权限"/>
  const enabled=env.data?.mock_enabled
  return <div className={s.page}>
    <div className={s.line}><h1>{showOrders ? '模拟订单' : '资金管理'}</h1><small>金额单位：元 · 北京时间</small>
      <Button className={s.refresh} icon={<ReloadOutlined/>} loading={env.isFetching} onClick={()=>void client.invalidateQueries({queryKey:['operations','funds']})}>刷新</Button></div>
    {env.isError ? <Failure error={env.error} retry={env.refetch}/> : enabled===undefined ? <Spin/> : <>
      <Alert showIcon type={enabled?'warning':'info'} message={enabled ? '隔离演示环境 · 模拟，不涉及真实资金' : '模拟支付未启用'} />
      {showOrders ? enabled && <Orders key={id} id={id} finance={finance} legacy={user.funds_open === undefined}/> : id ?
        <Wallet key={`${id}:${entry}`} id={id} entryId={entry} finance={finance}/> : <History finance={finance} mock={enabled}/>}
    </>}
  </div>
}

import { useState, type ReactNode } from 'react'
import { Alert, Button, Empty, Pagination, Spin } from 'antd'
import type { UseQueryResult } from '@tanstack/react-query'
import { ApiError } from './api'
import { useRead, type Balance, type Key, type Page } from './consoleApi'
import { time, todayShanghai } from './insightUi'
import s from './Console.module.css'

export function Read<T>({query, children}: {query: UseQueryResult<T>; children: (value: T) => ReactNode}) {
  if (query.isPending) return <div role="status"><Spin size="small" /> 正在加载…</div>
  if (query.isError) {
    const status = query.error instanceof ApiError && query.error.status
    return <Alert showIcon type="error" message={status === 400 ? '查询条件无效，请检查日期与标识。' : status === 404 ? '未找到记录' : '服务暂不可用'}
      action={<Button onClick={() => void query.refetch()}>重试</Button>} />
  }
  return children(query.data)
}

export function Cash({data}: {data: Balance}) {
  return <section className={s.cash}>
    <div>可用余额（元）<strong>{data.available ?? '未知'}</strong></div>
    <div>账户余额（元）<strong>{data.balance ?? '未知'}</strong></div>
    <div>当前冻结（元）<strong>{data.reserved ?? '未知'}</strong></div>
    <small>查询于 {time(data.checked_at)} · 北京时间</small>
  </section>
}

export function Choice({name, label, options}: {name: string; label: string; options: Record<string, string>}) {
  return <select name={name} aria-label={label}><option value="">全部{label}</option>
    {Object.entries(options).map(([id, text]) => <option key={id} value={id}>{text}</option>)}
  </select>
}

export function Field({name, label, value}: {name: string; label: string; value?: string}) {
  return <input defaultValue={value} name={name} aria-label={label} placeholder={label} maxLength={150} autoComplete="off" />
}

export function KeyPicker({active = false, change}: {active?: boolean; change?: (id: string) => void}) {
  const [page, setPage] = useState(1)
  const keys = useRead<Page<Key>>(`api-keys?page=${page}&page_size=100${active ? '&status=active' : ''}`)
  const [selected, setSelected] = useState<Key>()
  return <Read query={keys}>{data => <>
    <select aria-label="按 Key 筛选" name="key_id" value={selected?.id ?? ''} onChange={e => {
      setSelected(data.items.find(k => k.id === e.target.value)); change?.(e.target.value)
    }}>
      <option value="">{active ? '全部有效 Key 与授权' : '全部 Key（含已吊销）'}</option>
      {selected && !data.items.some(k => k.id === selected.id) && <option value={selected.id}>{selected.name} · {selected.masked_key}</option>}
      {data.items.map(k => <option key={k.id} value={k.id}>{k.name} · {k.masked_key}{k.status === 'revoked' && '（已吊销）'}</option>)}
    </select>
    <Pagination aria-label="Key 选项分页" simple current={page} pageSize={100} total={data.total} onChange={setPage} hideOnSinglePage showSizeChanger={false} />
  </>}</Read>
}

type Resource = 'usage' | 'ledger' | 'holds' | 'orders' | 'api-keys'
const dates = {usage: '请求发起', ledger: '记账', holds: '创建', orders: '创建'}
export function List<T>({resource, fields, children, initial = {}}: {initial?: Record<string,string>; resource: Resource; fields?: ReactNode; children: (items: T[]) => ReactNode}) {
  const [page, setPage] = useState(1)
  const [filters, setFilters] = useState<Record<string,string>>(initial)
  const [reset, setReset] = useState(0)
  const [invalid, setInvalid] = useState(false)
  const held = resource === 'holds' && filters.status === 'held'
  const exact = filters.request_id || filters.entry_id || filters.order_id
  const query = new URLSearchParams({...filters, page: String(page), page_size: '20'})
  const list = useRead<Page<T>>(`${resource}?${query}`)
  function search(next: Record<string,string>) {
    if (next.status === 'held') { delete next.date_from; delete next.date_to }
    const {date_from: a, date_to: b} = next
    if ((a || b) && (!a || !b || a > b || Date.parse(b) - Date.parse(a) >= 90 * 86400000)) return setInvalid(true)
    setInvalid(false); setPage(1); setFilters(next)
    if (page === 1 && JSON.stringify(filters) === JSON.stringify(next)) void list.refetch()
  }
  return <section className={s.card}>
    <form key={reset} className={s.filters} onSubmit={e => {
      e.preventDefault()
      const next: Record<string,string> = {}
      new FormData(e.currentTarget).forEach((v, k) => { if (String(v).trim()) next[k] = String(v).trim() })
      search(next)
    }}>
      {fields}
      {resource !== 'api-keys' && <>
        <input aria-label="开始日期" type="date" name="date_from" max={todayShanghai()} />至
        <input aria-label="结束日期" type="date" name="date_to" max={todayShanghai()} />
      </>}
      <Button type="primary" htmlType="submit" loading={list.isFetching}>查询</Button>
      <Button onClick={() => {setReset(reset + 1); search(initial)}}>重置</Button>
    </form>
    {invalid && <Alert type="warning" message="请同时填写开始和结束日期，按顺序最多 90 天。" />}
    <Read query={list}>{data => <>
      <small>{resource !== 'api-keys' && `按${dates[resource]}时间 · ${held ? '全部当前冻结' : filters.date_from ? `${filters.date_from} 至 ${filters.date_to}` : exact ? '跨日期查询' : '默认近 7 日'} · `}
        {resource === 'usage' ? `已记录 ${data.total} 次 · 已完成 ${data.completed ?? '未知'} 次` : `共 ${data.total} 条`}</small>
      {data.items.length ? children(data.items) : <Empty description="暂无匹配记录" />}
      <Pagination current={page} total={data.total} pageSize={20} onChange={setPage} showSizeChanger={false} hideOnSinglePage />
    </>}</Read>
  </section>
}
